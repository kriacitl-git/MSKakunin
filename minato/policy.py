"""Pure scheduling rules. Times and day boundaries are local to the facility."""
from datetime import date, datetime, timedelta
from dataclasses import dataclass
import re
from unicodedata import normalize
from zoneinfo import ZoneInfo

JST = ZoneInfo('Asia/Tokyo')
SEARCH = 'バドミントン'
DISTRICTS = {'赤坂','高輪','麻布','芝','芝浦港南'}
TYPES = {'学校','いきいきプラザ','スポーツ施設','その他'}
MAX_AGE = timedelta(minutes=5)


def clean(value):
    return ''.join(normalize('NFKC',value).split())


def require(condition):
    if not condition:
        raise ValueError('unverified')


def now():
    return datetime.now(JST)


def wait_until(target, clock, sleep):
    while (left := (target - clock()).total_seconds()) > 0:
        sleep(min(left, 20))


def opening(today):
    return datetime.combine(today, datetime.min.time(), tzinfo=JST).replace(hour=5)


def usable(day, category, at):
    at = at.astimezone(JST)
    remaining = (day - at.date()).days
    return category == '学校' and at.hour >= 5 and remaining >= 5


@dataclass(frozen=True)
class Target:
    day: date
    building: str
    room: str
    category: str
    start: str
    end: str
    people: int
    purpose: str

def stamp(value):
    t = datetime.fromisoformat(value)
    require(t.tzinfo is not None)
    return t.astimezone(JST)


def fresh(data, at):
    start, end = stamp(data['検索開始日時']), stamp(data['確認日時'])
    return start <= end <= at and at-start <= MAX_AGE


def validate(data, at):
    require(fresh(data, at) and data['エラー'] == [])
    require(data['対象条件']['purpose'] == SEARCH)
    require(data['対象条件']['day_codes'] == list('12345679'))
    require(set(data['地区別']) == DISTRICTS)
    counts = {}
    for r in data['空き枠']:
        cat = (r['地区'],r['施設種別'])
        require(cat[0] in DISTRICTS and cat[1] in TYPES)
        counts[cat] = counts.get(cat,0)+1
    for district, status in data['地区別'].items():
        require(set(status) == TYPES)
        for category, result in status.items():
            n = counts.get((district,category),0)
            require(result['件数'] == n and result['状態'] == ('空きあり' if n else '空きなし'))


def candidates(data, policy, at):
    validate(data, at)
    first, last = map(date.fromisoformat,(policy['from'],policy['until']))
    require(first <= last)
    excluded = set(map(date.fromisoformat, policy['exclude']))
    purpose = policy['purpose']
    require(isinstance(purpose,str) and clean(purpose) == purpose and 1 <= len(purpose) <= 50)
    require(purpose != SEARCH and purpose.isprintable())
    result = {}
    for r in data['空き枠']:
        day = date.fromisoformat(r['日付'])
        category = r['施設種別']
        if not first <= day <= last or day in excluded or not usable(day,category,at):
            continue
        if category != '学校':
            continue
        require(type(r['祝日']) is bool)
        if day.weekday() < 5 and (r['開始'] < '17:00' or r['終了'] < '19:00'):
            continue
        building = clean(r['施設名'])
        full = clean(r['施設・区分'])
        require(building and full.startswith(building+'・'))
        room = full[len(building)+1:]
        if not re.fullmatch(r'体育館全面(?:\((?:平日|休日)\))?', room):
            continue
        start,end = r['開始'],r['終了']
        require(all(re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',v) for v in (start,end)))
        require(start < end)
        minutes = (int(end[:2])-int(start[:2]))*60+int(end[-2:])-int(start[-2:])
        for priority, rule in enumerate(policy['rules']):
            if (building,room,category) != (clean(rule['building']),clean(rule['room']),rule['category']):
                continue
            if day.isoweekday() not in rule['weekdays'] or [start,end] not in rule['times']:
                continue
            people = policy['people_6h'] if minutes >= 360 else policy['people']
            require(type(people) is int and 1 <= people <= 99)
            match = Target(day,building,room,category,start,end,people,purpose)
            key = (day,priority,rule['times'].index([start,end]))
            require(key not in result)
            result[key] = match
            break
    return [result[k] for k in sorted(result)]
