"""Fictitious desktop UI. Every browser request is intercepted, including login."""
from datetime import date
import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import portal
from policy import Target

TARGET = Target(date(2038, 1, 10), '架空小学校', '体育館全面(休日)', '学校',
                '18:00', '21:00', 12, '模擬種目')
DAY = '1月10日(日曜)2038年'
ROOM = '体育館全面（休日）'
TIME = '18時00分～21時00分'
PURPOSE = '<option>模擬種目</option>'
MENU = """<button>ログアウト</button><a id="nav-home" href="home">ホーム</a>
<a href="#menu">予約 ▼</a><a id="menu" href="bookings">予約の確認・取消</a>"""
FORM = f"""<p>No.1 架空小学校 {DAY}</p><table>
<tr><th>利用時間</th><td>{TIME}</td></tr><tr><th>施設</th><td>{ROOM}</td></tr>
<tr><th>利用目的（必須）</th><td><select><option>バドミントン</option>{PURPOSE}</select></td></tr>
<tr><th>利用人数 必須</th><td><input type="text"></td></tr>
<tr><th>利用料金</th><td>1,700円</td></tr></table>"""
ASK = '予約申込処理を行います。よろしいですか？'
PAGES = {
    '': '<button id="btn-login" onclick="location.href=\'login\'">ログイン</button>',
    'login': """<form method="post" action="home"><button id="btn-login" type="button">ログイン</button>
                <div id="login"><input type="tel" id="userId" name="id">
                <input type="password" name="password" id="password"><button id="btn-go" type="submit">ログイン</button></div></form>""",
    'home': MENU + """<h2>空き状況検索</h2><form action="search">
      <select id="bname" name="building"><option>選択</option><option>架空小学校</option></select>
      <select id="purpose" name="purpose"><option>会議</option><option>バドミントン</option></select>
      <input type="date" id="daystart" name="date">
      <select id="days" name="period"><option>1週間</option><option>1日</option></select>
      <div id="day-check-area"><input type="checkbox" name="day" checked></div>
      <div id="timezone-check-area"><input type="checkbox" name="time" checked></div>
      <button id="btn-go">検索</button></form>""",
    'bookings': MENU + """<h2>予約受付一覧</h2><table><tr><th>予約番号</th>
      <th>利用日</th><th>時間</th><th>館・施設</th></tr><tr><td>00000001</td>
      <td>1月9日(土曜)<br>2038年</td><td>12時00分～15時00分</td><td>架空中学校</td></tr></table>""",
    'search': MENU + '<h2>空き状況</h2><a href="daily">日付順</a>',
    'daily': MENU + f"""<h2>空き状況</h2><div id="searchCondition">架空小学校でバドミントンをする</div>
      <div id="unreserved-list"><h3>{DAY}</h3><table>
      <tr><th>館</th><th>施設</th><th>時間帯</th><th>予約</th></tr>
      <tr><td>架空小学校</td><td>{ROOM}</td><td>{TIME}</td>
      <td><button onclick="location.href='detail'">予約</button></td></tr></table></div>""",
    'detail': MENU + '<h2>予約内容確認</h2>' + FORM +
              f"""<button onclick="if(confirm('{ASK}')) location.href='done'">✓ 予約</button>""",
    'done': MENU + f"""<h2>予約完了</h2><p>No.1 架空小学校 {DAY}</p><table>
      <tr><th>予約番号</th><td>00000002</td></tr><tr><th>時間</th><td>{TIME}</td></tr>
      <tr><th>施設</th><td>{ROOM}</td></tr><tr><th>利用目的</th><td>模擬種目</td></tr>
      <tr><th>利用人数</th><td>12人</td></tr><tr><th>利用料金</th><td>1,700円</td></tr></table>"""
}


class PortalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv('MINATO_TEST_CHROMIUM'),
                                         chromium_sandbox=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.pages = PAGES.copy()
        self.visits = []
        context = self.browser.new_context(offline=True, service_workers='block')
        self.addCleanup(context.close)
        context.route('**/*', self.respond)
        self.page = context.new_page()
        self.page.set_default_timeout(2500)

    def respond(self, route):
        from urllib.parse import parse_qs
        request = route.request
        name = urlsplit(request.url).path.removeprefix('/web/')
        if not portal.allowed(request.url) or name not in self.pages:
            route.abort()
            return
        self.visits.append(name)
        if name == 'search':
            self.search = parse_qs(urlsplit(request.url).query)
        if name == 'home' and request.method == 'POST':
            self.login = parse_qs(request.post_data)
        route.fulfill(content_type='text/html; charset=utf-8', body=self.pages[name])

    def detail(self):
        self.page.goto(portal.HOME + 'detail')

    def test_login_reservations_search_and_booking(self):
        portal.login(self.page, '00000000', 'fixture-only')
        self.assertEqual(self.login, {'id': ['00000000'], 'password': ['fixture-only']})
        self.assertEqual(portal.reservations(self.page), {date(2038, 1, 9)})
        portal.find_slot(self.page, TARGET)
        self.assertEqual(self.search, {'building': ['架空小学校'], 'purpose': ['バドミントン'],
                                       'date': ['2038-01-10'], 'period': ['1日']})
        portal.prepare(self.page, TARGET)
        self.assertEqual(self.page.locator('option:checked').inner_text(), '模擬種目')
        self.assertEqual(self.page.locator('input').input_value(), '12')
        self.assertNotIn('done', self.visits)
        portal.submit(self.page, TARGET, lambda: True)
        self.assertEqual(self.visits.count('done'), 1)

    def test_incomplete_existing_reservations(self):
        self.pages['bookings'] += '<button>さらに表示</button>'
        self.page.goto(portal.HOME + 'home')
        with self.assertRaises(ValueError):
            portal.reservations(self.page)

    def test_wrong_time_in_search(self):
        self.pages['daily'] = PAGES['daily'].replace(TIME, '15時00分～18時00分')
        self.page.goto(portal.HOME + 'home')
        with self.assertRaises(ValueError):
            portal.find_slot(self.page, TARGET)
        self.assertNotIn('detail', self.visits)

    def test_no_submission_on_mismatch(self):
        for before, after in [(PURPOSE, ''), (DAY, '1月11日(月曜)2038年'), (ROOM, '体育館半面Ａ（休日）'),
                              (TIME, '15時00分～18時00分'),
                               ('ログアウト', 'ログイン')]:
            with self.subTest(change=before):
                self.pages['detail'] = PAGES['detail'].replace(before, after)
                self.detail()
                with self.assertRaises(ValueError):
                    portal.prepare(self.page, TARGET)
                self.assertNotIn('done', self.visits)

    def test_school_hire_price_is_not_a_filter(self):
        for change in ('', '<tr><th>利用料金</th><td>3,400円</td></tr>'):
            self.pages['detail'] = PAGES['detail'].replace('<tr><th>利用料金</th><td>1,700円</td></tr>',change)
            self.detail()
            portal.prepare(self.page, TARGET)
            self.assertNotIn('done', self.visits)

    def test_do_not_add_equipment_or_pay(self):
        self.pages['detail'] += '<button>設備予約へ</button>'
        self.detail()
        with self.assertRaises(ValueError):
            portal.prepare(self.page, TARGET)
        self.assertNotIn('done',self.visits)

    def test_recheck_after_form_changes(self):
        self.detail()
        portal.prepare(self.page, TARGET)
        self.page.locator('select').select_option(label='バドミントン')
        with self.assertRaises(ValueError):
            portal.submit(self.page, TARGET, lambda: True)
        self.assertNotIn('done', self.visits)

    def test_unexpected_prompt(self):
        self.pages['detail'] = PAGES['detail'].replace(ASK, '設備も追加しますか？')
        self.detail()
        portal.prepare(self.page, TARGET)
        with self.assertRaises(ValueError):
            portal.submit(self.page, TARGET, lambda: True)
        self.assertNotIn('done', self.visits)

    def test_guard_expires_during_confirmation(self):
        self.detail()
        portal.prepare(self.page, TARGET)
        checks = iter([True, False])
        with self.assertRaises(ValueError):
            portal.submit(self.page, TARGET, lambda: next(checks))
        self.assertNotIn('done', self.visits)

    def test_completion_without_number_is_not_success(self):
        self.pages['done'] = PAGES['done'].replace('00000002', '未発行')
        self.detail()
        portal.prepare(self.page, TARGET)
        with self.assertRaises(ValueError):
            portal.submit(self.page, TARGET, lambda: True)
        self.assertEqual(self.visits.count('done'), 1)


if __name__ == '__main__':
    unittest.main()
