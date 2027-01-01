"""Scan v5 once. LINE keeps weekends/holidays, booking also sees weekday nights."""
from collections import Counter
from copy import deepcopy
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

MANIFEST = 'e6ea3a3ffa7bf6b27bd62ba1e020f7594a6cc1ffbcf83db2ec49e72fe3af908f'
DAYS = ('1', '2', '3', '4', '5', '6', '7', '9')
COMPLETE = ('空きあり', '空きなし')


def load_v5(source):
    manifest = (source / 'manifest.json').read_bytes()
    if sha256(manifest).hexdigest() != MANIFEST:
        raise ValueError('MANIFEST_HASH_MISMATCH')
    for name, info in json.loads(manifest)['files'].items():
        if sha256((source / name).read_bytes()).hexdigest() != info['sha256']:
            raise ValueError('SOURCE_HASH_MISMATCH')
    sys.path.insert(0, str(source))
    import run_all_districts as runner
    return runner, runner.load_source()


def worker(runner, module, destination):
    # v5 reads this flag when filtering, then drops it. Preserve it across
    # pagination without replaying a request or modifying the verified archive.
    validate = runner.validate_json_body
    collect = module.collect_district
    holidays = {}

    def capture(raw):
        payload = validate(raw)
        for record in payload['results']:
            key = str(record['useYmd'])
            holiday = str(record['holidayFlg']) == '4'
            if holidays.setdefault(key, holiday) != holiday:
                raise ValueError('INCONSISTENT_HOLIDAY')
        return payload

    def include_nights(*args):
        rows = collect(*args)
        result = []
        for row in rows:
            day = date.fromisoformat(row['日付'])
            holiday = holidays[day.strftime('%Y%m%d')]
            if day.weekday() >= 5 or holiday or (row['開始'] >= '17:00' and row['終了'] >= '19:00'):
                result.append(dict(row, 祝日=holiday))
        return result

    module.DAY_CODES = DAYS
    runner.validate_json_body = capture
    module.collect_district = include_nights
    try:
        runner.scan(module, destination)
    finally:
        runner.validate_json_body = validate
        module.collect_district = collect


def line_only(data):
    line = deepcopy(data)
    if line['対象条件']:
        line['対象条件']['day_codes'] = ['6', '7', '9']
    line['空き枠'] = [r for r in line['空き枠']
                    if r.pop('祝日') or date.fromisoformat(r['日付']).weekday() >= 5]
    counts = Counter((r['地区'], r['施設種別']) for r in line['空き枠'])
    for district, categories in line['地区別'].items():
        for category, info in categories.items():
            count = counts[district, category]
            if '件数' in info:
                info['件数'] = count
            if info['状態'] in COMPLETE:
                info['状態'] = '空きあり' if count else '空きなし'
    return line


def save(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    temp.replace(path)


def run(source, output):
    output.mkdir(parents=True, exist_ok=True)
    line, booking = output / 'minato-result.json', output / 'minato-booking.json'
    booking.unlink(missing_ok=True)
    line.unlink(missing_ok=True)
    with TemporaryDirectory(dir=output) as work:
        error = None
        try:
            subprocess.run([sys.executable, '-IB', __file__, str(source), work, '--worker'],
                           timeout=300, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            error = 'OverallDeadlineExceeded'
        except subprocess.CalledProcessError:
            error = 'WorkerExit'
        checkpoint = Path(work) / 'diagnostic.json'
        state = json.loads(checkpoint.read_bytes()) if checkpoint.is_file() else {}
    errors = state.get('errors', [])
    statuses = state.get('districts', {})
    complete = (state.get('phase') == 'finished' and state.get('finished_at') and
                len(statuses) == 5 and all(len(group) == 4 and
                all(c['状態'] in COMPLETE for c in group.values()) for group in statuses.values()))
    if error or (not complete and not errors):
        errors.append({'phase': state.get('phase', 'scan'), 'exception_type': error or 'IncompleteScan'})
    data = {'確認日時': state.get('finished_at'), '対象条件': state.get('requested'),
            '地区別': statuses, '空き枠': state.get('slots', []), 'エラー': errors, '証跡': None}
    if errors:
        diagnostic = output / 'minato-run' / 'diagnostic.json'
        diagnostic.parent.mkdir(exist_ok=True)
        save(diagnostic, dict(state, errors=errors))
        data['証跡'] = str(diagnostic.resolve())
    save(line, line_only(data))
    if errors:
        return 2
    save(booking, dict(data, 検索開始日時=state['started_at']))
    return 0


if __name__ == '__main__':
    source, output = (Path(arg).resolve() for arg in sys.argv[1:3])
    if sys.argv[3:] == ['--worker']:
        worker(*load_v5(source), output)
    else:
        sys.exit(run(source, output))
