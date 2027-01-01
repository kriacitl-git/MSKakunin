"""No outbound calls. Only synthetic sign-in and reservation list pages."""
import os
from datetime import date
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, Mock
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import inspect_login as app

ENV = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REF='refs/heads/main',
           GITHUB_REPOSITORY_ID='1469723374', GITHUB_RUN_ATTEMPT='1',
           GITHUB_ACTOR='owner', GITHUB_REPOSITORY_OWNER='owner')
MENU = '''<button>ログアウト</button><a href="#menu">予約 ▼</a>
          <a id="menu" href="list">予約の確認・取消</a>'''
PAGES = {
    '': '<button id="btn-login" onclick="location.href=\'login\'">ログイン</button>',
    'login': '''<form method="post" action="home"><button id="btn-login" type="button">ログイン</button>
        <div id="login"><input type="tel" id="userId" name="userId">
        <input type="password" name="password" id="password">
        <button id="btn-go" type="submit">ログイン</button></div></form>''',
    'home': MENU,
    'list': MENU + '''<h2>予約受付一覧</h2>
        <table><tr><th>予約番号</th><th>利用日</th><th>時間</th><th>館・施設</th></tr>
        <tr><td>00000001</td><td>1月9日(土曜)<br>2027年</td>
        <td>12時00分～15時00分</td><td>架空中学校</td></tr></table>
        <button onclick="location.href='cancel'">取消</button>'''
}


class Rules(unittest.TestCase):
    def test_manual_owner_main_only(self):
        self.assertTrue(app.permitted(ENV))
        for k in ENV:
            with self.subTest(key=k):
                self.assertFalse(app.permitted({**ENV,k:'other'}))
    def test_missing_credentials(self):
        with patch.dict(os.environ,ENV,clear=True):
            self.assertEqual(app.check(),'NOT_CONFIGURED')

    def test_manual_read_outside_application_hours(self):
        # The clock is fixed at 00:13 JST. Authentication and all I/O are mocked.
        env = dict(ENV, MINATO_USER='00000000', MINATO_PASSWORD='fixture')
        with patch.dict(os.environ,env,clear=True), \
             patch.object(app,'datetime',create=True) as clock, \
             patch('playwright.sync_api.sync_playwright') as driver, \
             patch.object(app,'ReadOnly'), patch.object(app,'login') as sign_in, \
             patch.object(app,'reservations') as read:
            clock.now.return_value.hour=0
            clock.now.return_value.minute=13
            self.assertEqual(app.check(),'OK')
            sign_in.assert_called_once()
            read.assert_called_once()
            driver.return_value.__enter__.return_value.chromium.launch.return_value.close.assert_called_once()

    def test_list_error_after_login_does_not_repeat_login(self):
        env = dict(ENV, MINATO_USER='00000000', MINATO_PASSWORD='fixture')
        with patch.dict(os.environ,env,clear=True), \
             patch('playwright.sync_api.sync_playwright') as driver, \
             patch.object(app,'ReadOnly'), patch.object(app,'login') as sign_in, \
             patch.object(app,'reservations',side_effect=ValueError('fixture')):
            self.assertEqual(app.check(),'LIST_UNVERIFIED')
            sign_in.assert_called_once()
            driver.return_value.__enter__.return_value.chromium.launch.return_value.close.assert_called_once()

    def test_wrong_event_never_starts_the_browser(self):
        env = dict(ENV, GITHUB_EVENT_NAME='schedule', MINATO_USER='00000000', MINATO_PASSWORD='fixture')
        with patch.dict(os.environ,env,clear=True), patch('playwright.sync_api.sync_playwright') as driver:
            with self.assertRaises(ValueError):
                app.check()
            driver.assert_not_called()

    def test_https_origin(self):
        self.assertTrue(app.allowed(app.HOME))
        for url in ['http://web101.rsv.ws-scs.jp/web/', 'https://web101.rsv.ws-scs.jp.invalid/web/',
                    'https://web101.rsv.ws-scs.jp/other/', 'https://example.org/web/']:
            self.assertFalse(app.allowed(url))


class Requests(unittest.TestCase):
    def setUp(self):
        self.page=Mock()
        self.guard=app.ReadOnly(self.page)
        self.endpoint=app.HOME+'home'
        self.guard.arm(self.endpoint)

    def route(self, url=None, method='POST', main=True):
        route=Mock()
        req=route.request
        req.url=url or self.endpoint
        req.method=method
        req.frame=self.page.main_frame if main else Mock()
        req.is_navigation_request.return_value=True
        route.fetch.return_value.status=200
        return route

    def test_read_only_after_sign_in(self):
        route=self.route()
        self.guard.intercept(route)
        route.fetch.assert_called_once_with(max_redirects=0,timeout=12000)
        route.fulfill.assert_called_once()
        self.guard.verify()
        read=self.route(app.HOME+'list','GET')
        self.guard.intercept(read)
        read.fetch.assert_called_once_with(max_redirects=0,timeout=12000)
        read.fulfill.assert_called_once()
        for url in (self.endpoint,app.HOME+'other'):
            write=self.route(url)
            self.guard.intercept(write)
            write.abort.assert_called_once()
            write.fetch.assert_not_called()
            with self.assertRaises(ValueError):
                self.guard.verify()

    def test_no_external_get_redirect(self):
        self.guard.intercept(self.route())
        self.guard.verify()
        route=self.route(app.HOME+'list','GET')
        route.fetch.return_value.status=302
        route.fetch.return_value.headers={'location':'https://other.invalid/web/'}
        self.guard.intercept(route)
        route.abort.assert_called_once()
        route.fulfill.assert_not_called()
        with self.assertRaises(ValueError):
            self.guard.verify()

    def test_every_redirect_is_validated_without_replaying_login(self):
        route=self.route()
        route.fetch.return_value.status=302
        route.fetch.return_value.headers={'location':'next'}
        fetch=self.page.context.request.fetch
        fetch.return_value.status=302
        fetch.return_value.headers={'location':'https://other.invalid/web/'}
        self.guard.intercept(route)
        fetch.assert_called_once_with(app.HOME+'next',method='GET',max_redirects=0,timeout=12000)
        route.abort.assert_called_once()
        route.fulfill.assert_not_called()
        with self.assertRaises(ValueError):
            self.guard.verify()

    def test_no_unexpected_writes(self):
        for route in (self.route(main=False), self.route(method='PUT'),
                      self.route(app.HOME+'other'), self.route(method='DELETE')):
            guard=app.ReadOnly(self.page)
            guard.arm(self.endpoint)
            guard.intercept(route)
            route.abort.assert_called_once()
            route.fetch.assert_not_called()
            self.assertTrue(guard.blocked)

    def test_no_external_or_body_preserving_redirect(self):
        for status,location in [(307,'home'), (308,'home'), (302,'https://other.invalid/web/')]:
            guard=app.ReadOnly(self.page)
            guard.arm(self.endpoint)
            route=self.route()
            route.fetch.return_value.status=status
            route.fetch.return_value.headers={'location':location}
            guard.intercept(route)
            route.abort.assert_called_once()
            route.fulfill.assert_not_called()
            with self.assertRaises(ValueError):
                guard.verify()


class UI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv('MINATO_TEST_CHROMIUM'),
                                         chromium_sandbox=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.pages=PAGES.copy()
        self.requests=[]
        ctx=self.browser.new_context(offline=True,service_workers='block')
        self.addCleanup(ctx.close)
        ctx.route('**/*',self.respond)
        self.page=ctx.new_page()
        self.page.set_default_timeout(2000)

    def respond(self, route):
        req=route.request
        name=urlsplit(req.url).path.removeprefix('/web/')
        self.requests.append((name,req.method))
        if app.allowed(req.url) and name in self.pages:
            route.fulfill(content_type='text/html; charset=utf-8',body=self.pages[name])
        else:
            route.abort()

    def test_login_and_read_only(self):
        app.login(self.page,'00000000','sample')
        self.assertEqual(app.reservations(self.page),{date(2027,1,9)})
        self.assertEqual(self.requests,[('','GET'),('login','GET'),('home','POST'),('list','GET')])

    def test_no_password_in_url_or_external_form(self):
        for change in ['method="post" action="https://other.invalid/web/"',
                       'method="get" action="home"']:
            self.pages['login']=PAGES['login'].replace('method="post" action="home"',change)
            with self.assertRaises(ValueError):
                app.login(self.page,'00000000','sample')
            self.assertEqual(self.page.locator('#password').input_value(),'')
        self.assertNotIn('POST',[method for _,method in self.requests])

    def test_unexpected_post_from_listing_fails_check(self):
        guard=app.ReadOnly(self.page)
        guard.sent=True
        # Keep all fixture reads offline. Only unexpected writes exercise the guard here.
        self.page.route('**/*',lambda r: r.fallback() if r.request.method=='GET' else guard.intercept(r))
        self.pages['list'] += """<script>fetch('other',{method:'POST'}).catch(()=>{})</script>"""
        self.page.goto(app.HOME+'home')
        with self.page.expect_event('requestfailed', lambda req: req.method=='POST'):
            app.reservations(self.page)
        with self.assertRaises(ValueError):
            guard.verify()
        self.assertNotIn(('other','POST'),self.requests)

    def test_incomplete_list_is_rejected(self):
        self.pages['list']+='<button>さらに表示</button>'
        self.page.goto(app.HOME+'home')
        with self.assertRaises(ValueError):
            app.reservations(self.page)


if __name__=='__main__':
    unittest.main()
