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

    def test_diagnostic_has_no_site_response_or_credentials(self):
        env = dict(ENV, MINATO_USER='00000000', MINATO_PASSWORD='fixture')
        with patch.dict(os.environ,env,clear=True), patch('playwright.sync_api.sync_playwright'), \
                patch.object(app,'login',side_effect=ValueError('private response')), \
                patch('builtins.print') as output:
            self.assertEqual(app.check(),'UNVERIFIED')
            output.assert_called_once_with('Verification step:', 'HOME', 'NOT_CONFIRMED')

    def test_public_form_wiring(self):
        control=Mock()
        info={'action':app.HOME+'index.jsp',
              'handler':'javascript:submitLogin(document.form1,gRsvWUserAttestationLoginAction, event);',
              'submit':'return false;'}
        control.evaluate.return_value=info
        self.assertEqual(app.validated_login_action(control),app.HOME+'rsvWUserAttestationLoginAction.do')
        for key in info:
            control.evaluate.return_value={**info,key:'unexpected'}
            with self.assertRaises(ValueError):
                app.validated_login_action(control)

    def test_https_origin(self):
        self.assertTrue(app.allowed(app.HOME))
        for url in ['http://web101.rsv.ws-scs.jp/web/', 'https://web101.rsv.ws-scs.jp.invalid/web/',
                    'https://web101.rsv.ws-scs.jp/other/', 'https://example.org/web/']:
            self.assertFalse(app.allowed(url))


class Requests(unittest.TestCase):
    def setUp(self):
        self.page=Mock()
        self.guard=app.ReadOnly(self.page)
        self.endpoint=app.HOME+'rsvWUserAttestationLoginAction.do'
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

    def widget(self,method='GET',resource='document',main=False):
        self.page.main_frame.url=app.HOME
        route=self.route('https://www.google.com/recaptcha/api2/anchor',method,main)
        req=route.request
        req.resource_type=resource
        req.is_navigation_request.return_value=resource=='document'
        if not main:
            req.frame.parent_frame=self.page.main_frame
            req.frame.url='https://www.google.com/recaptcha/api2/anchor'
        return route

    def test_widget_resources_and_frame(self):
        for route in [self.widget('GET','script',True),self.widget(),
                      self.widget('POST','xhr'),self.widget('GET','stylesheet')]:
            self.guard.intercept(route)
            route.fetch.assert_called_once_with(max_redirects=0,timeout=12000)
            route.fulfill.assert_called_once()
            self.assertFalse(self.guard.sent)
        self.assertTrue(self.guard.widget_loaded)

    def test_no_widget_form_or_main_frame_submission(self):
        for route in [self.widget('POST','xhr',True),self.widget('POST','document'),
                      self.widget('GET','document',True),self.widget('PUT','xhr'),
                      self.widget('GET','fetch',True)]:
            guard=app.ReadOnly(self.page)
            guard.intercept(route)
            route.fetch.assert_not_called()
            route.abort.assert_called_once()
            self.assertFalse(guard.sent)

    def test_no_widget_redirect_or_foreign_frame(self):
        for route in [self.widget(),self.widget('POST','fetch')]:
            guard=app.ReadOnly(self.page)
            if route.request.method=='GET':
                route.fetch.return_value.status=302
            else:
                route.request.frame.url=app.HOME
            guard.intercept(route)
            route.abort.assert_called_once()
            route.fulfill.assert_not_called()
            self.assertFalse(guard.widget_loaded)

    def test_reject_widget_lookalikes(self):
        for url in ['https://www.google.com.invalid/recaptcha/api.js',
                    'http://www.google.com/recaptcha/api.js',
                    'https://www.google.com/recaptcha/../other',
                    'https://www.google.com/recaptcha/%2e%2e/other',
                    'https://www.google.com/other','https://user@www.google.com/recaptcha/']:
            self.assertIsNone(app.widget_origin(url))

    def test_widget_waits_for_frame_before_input(self):
        frame=Mock(parent_frame=self.page.main_frame,url="https://www.google.com/recaptcha/api2/anchor")
        self.page.frames=[frame]
        self.page.locator.return_value.count.return_value=1
        self.guard.widget_loaded=True
        app.wait_for_widget(self.page,self.guard)
        frame.wait_for_load_state.assert_called_once_with("domcontentloaded")
        self.page.wait_for_event.assert_not_called()

    def test_widget_missing_stops_before_input(self):
        self.page.frames=[]
        self.page.locator.return_value.count.return_value=1
        with self.assertRaises(ValueError):
            app.wait_for_widget(self.page,self.guard)
        self.assertFalse(self.guard.sent)
        self.assertEqual(self.guard.step,'CHECK_WIDGET')

    def test_rejected_resource_after_response_is_never_sent(self):
        self.guard.intercept(self.route())
        route=self.widget('POST','fetch',True)
        self.guard.intercept(route)
        route.fetch.assert_not_called()
        route.abort.assert_called_once()
        self.assertEqual(self.guard.denied_resource,'WIDGET_FETCH_BLOCKED')
        self.assertFalse(self.guard.blocked)

    def test_widget_navigation_still_fatal_after_response(self):
        self.guard.intercept(self.route())
        route=self.widget('POST','document',True)
        self.guard.intercept(route)
        route.fetch.assert_not_called()
        route.abort.assert_called_once()
        with self.assertRaises(ValueError):
            self.guard.verify()

    def test_read_only_after_sign_in(self):
        route=self.route()
        self.guard.intercept(route)
        route.fetch.assert_called_once_with(max_redirects=0,timeout=12000)
        route.fulfill.assert_called_once()
        self.assertEqual(self.guard.auth_status,200)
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

    def test_credential_free_transition_is_single_use(self):
        guard=app.ReadOnly(self.page)
        guard.step='OPEN_FORM'
        route=self.route(app.HOME+'rsvWTransUserLoginAction.do')
        guard.intercept(route)
        route.fulfill.assert_called_once()
        self.assertFalse(guard.sent)
        guard.intercept(route)
        route.abort.assert_called_once()
        route.fetch.assert_called_once()
        self.assertTrue(guard.blocked)

    def test_unarmed_input_never_sends(self):
        for method in ('GET','HEAD','POST'):
            guard=app.ReadOnly(self.page)
            guard.step='FILL'
            route=self.route(app.HOME+'index.jsp',method)
            guard.intercept(route)
            route.fetch.assert_not_called()
            route.abort.assert_called_once()
            self.assertTrue(guard.blocked)
            self.assertFalse(guard.sent)

    def test_no_unexpected_writes(self):
        for route in (self.route(app.HOME+'index.jsp'), self.route(app.HOME+'rsvWUserLoginAction.do'), self.route(app.HOME+'rsvWUserAttestationLoginAction.do?x=1'), self.route(main=False), self.route(method='PUT'),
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



class Navigation(unittest.TestCase):
    """A local portal with separate form-based entry and authentication."""
    @classmethod
    def setUpClass(cls):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread

        class Site(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, html):
                self.send_response(200)
                self.send_header('Content-Type','text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write(html.encode())

            def do_GET(self):
                if '?' in self.path:
                    cls.query_received=True
                if self.path=='/web/':
                    self.reply("""<form method="post" action="index.jsp">
                        <button type="button" id="btn-login" onclick="this.form.action='rsvWTransUserLoginAction.do';this.form.submit()">ログイン</button></form>""")
                elif self.path=='/web/list':
                    self.reply(PAGES['list'])
                else:
                    self.send_error(404)

            def do_POST(self):
                data=self.rfile.read(int(self.headers.get('Content-Length','0')))
                cls.posts.append((self.path,b'fixture-only' in data))
                if self.path=='/web/rsvWTransUserLoginAction.do':
                    self.reply(PAGES['login'].replace('action="home"', 'action="index.jsp" name="form1" onsubmit="return false;"')
                               .replace('type="submit"', 'type="submit" onclick="javascript:submitLogin(document.form1,gRsvWUserAttestationLoginAction, event);"')
                               + "<script>var gRsvWUserAttestationLoginAction = "
                               + repr(cls.destination)
                               + ";function submitLogin(form,action,event){event.preventDefault();form.action=action;"
                               + cls.mutation + "form.submit();}</script>")
                elif self.path == '/web/rsvWUserAttestationLoginAction.do':
                    self.reply(cls.auth_page)
                else:
                    self.send_error(404)

        server=ThreadingHTTPServer(('127.0.0.1',0),Site)
        cls.addClassCleanup(server.server_close)
        Thread(target=server.serve_forever,daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.root='http://127.0.0.1:%d/web/' % server.server_port
        pw=sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser=pw.chromium.launch(executable_path=os.getenv('MINATO_TEST_CHROMIUM'),
                                       chromium_sandbox=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        type(self).posts=[]
        type(self).query_received=False
        type(self).auth_page=MENU.replace('>ログアウト','>✓ ログアウト')
        for name,value in [('HOME',self.root),('allowed',lambda url: url.startswith(self.root))]:
            patcher=patch.object(app,name,value)
            patcher.start()
            self.addCleanup(patcher.stop)
        ctx=self.browser.new_context(service_workers='block')
        self.addCleanup(ctx.close)
        self.page=ctx.new_page()
        self.page.set_default_timeout(2500)
        self.guard=app.ReadOnly(self.page)
        ctx.route('**/*',self.guard.intercept)

    def login_with(self, dest, mutation=''):
        type(self).destination=dest
        type(self).mutation=mutation
        app.login(self.page,'00000000','fixture-only',self.guard)

    def test_entry_then_login_and_listing(self):
        self.login_with('rsvWUserAttestationLoginAction.do')
        self.guard.verify()
        self.guard.step='READ_LIST'
        self.assertEqual(app.reservations(self.page,self.guard),{date(2027,1,9)})
        self.assertEqual(self.guard.step,'READ_LIST_DATA')
        self.guard.verify()
        self.assertEqual(self.posts,[('/web/rsvWTransUserLoginAction.do',False),('/web/rsvWUserAttestationLoginAction.do',True)])

    def test_returned_login_form_is_diagnostic_not_success(self):
        type(self).auth_page=PAGES['login']+'<p>利用者番号に誤りがあります。</p>'
        with self.assertRaises(Exception):
            self.login_with('rsvWUserAttestationLoginAction.do')
        self.assertEqual(self.guard.step,'CHECK_SESSION')
        self.assertEqual(self.guard.reason,'LOGIN_INPUT_MESSAGE')
        self.assertEqual(len(self.posts),2)

    def test_click_timeout_after_auth_response_is_diagnosed(self):
        from playwright.sync_api import Locator, TimeoutError
        type(self).auth_page=PAGES['login']
        original=Locator.click
        def click_then_timeout(locator, *args, **kwargs):
            is_go=locator.get_attribute('id')=='btn-go'
            result=original(locator,*args,**kwargs)
            if is_go:
                raise TimeoutError('synthetic navigation timeout')
            return result
        with patch.object(Locator,'click',click_then_timeout):
            with self.assertRaises(TimeoutError):
                self.login_with('rsvWUserAttestationLoginAction.do')
        self.assertEqual(self.guard.reason,'LOGIN_FORM_REMAINS')
        self.assertEqual(len(self.posts),2)

    def test_additional_authentication_stops_without_replay(self):
        type(self).auth_page='<h2>認証コード</h2><input><button>確認</button>'
        with self.assertRaises(Exception):
            self.login_with('rsvWUserAttestationLoginAction.do')
        self.assertEqual(self.guard.reason,'ADDITIONAL_AUTH_SCREEN')
        self.assertEqual(len(self.posts),2)

    def test_verification_screen_stops_without_replay(self):
        type(self).auth_page='<h2>ロボットではありません</h2><button>確認</button>'
        with self.assertRaises(Exception):
            self.login_with('rsvWUserAttestationLoginAction.do')
        self.assertEqual(self.guard.reason,'VERIFICATION_SCREEN')
        self.assertEqual(len(self.posts),2)

    def test_expiry_diagnosed_despite_denied_image(self):
        type(self).auth_page=('<img src="https://www.google.com/recaptcha/fixture.png">'
            '<h2>有効期限切れ事後メッセージ</h2><button>確認</button>')
        with self.assertRaises(Exception):
            self.login_with('rsvWUserAttestationLoginAction.do')
        self.assertEqual(self.guard.reason,'EXPIRY_NOTICE')
        self.assertEqual(self.guard.denied_resource,'WIDGET_IMAGE_BLOCKED')
        self.assertEqual(len(self.posts),2)

    def test_authenticated_list_after_denied_image(self):
        type(self).auth_page=MENU+'<img src="https://www.google.com/recaptcha/fixture.png">'
        self.login_with('rsvWUserAttestationLoginAction.do')
        self.assertEqual(self.guard.denied_resource,'WIDGET_IMAGE_BLOCKED')
        self.assertEqual(app.reservations(self.page,self.guard),{date(2027,1,9)})
        self.guard.verify()
        self.assertEqual(len(self.posts),2)

    def test_auth_challenge_with_logout_stops(self):
        type(self).auth_page='<button>ログアウト</button><h2>認証コード</h2>'
        with self.assertRaises(Exception):
            self.login_with('rsvWUserAttestationLoginAction.do')
        self.assertEqual(self.guard.reason,'ADDITIONAL_AUTH_SCREEN')
        self.assertEqual(len(self.posts),2)

    def test_unknown_authentication_screen_stops(self):
        type(self).auth_page='<h2>架空の個人情報</h2>'
        with self.assertRaises(Exception):
            self.login_with('rsvWUserAttestationLoginAction.do')
        self.assertEqual(self.guard.reason,'SESSION_SCREEN_UNRECOGNIZED')
        self.assertEqual(len(self.posts),2)

    def test_form_selected_login(self):
        self.login_with('rsvWUserAttestationLoginAction.do')
        self.guard.verify()
        self.assertEqual(self.posts,[('/web/rsvWTransUserLoginAction.do',False),('/web/rsvWUserAttestationLoginAction.do',True)])

    def test_reject_unrelated_login_destinations(self):
        for endpoint in ['other', 'index.jsp', 'rsvWTransUserLoginAction.do','rsvWUserLoginAction.do','rsvWUserAttestationLoginAction.do?x=1']:
            self.assertFalse(app.login_action(self.root+endpoint))

    def test_last_moment_get_is_never_sent(self):
        with self.assertRaises(Exception):
            self.login_with("rsvWUserAttestationLoginAction.do", "form.method='get';")
        self.assertFalse(self.query_received)
        self.assertEqual(self.guard.reason,'UNEXPECTED_READ')
        self.assertFalse(self.guard.sent)
        self.assertEqual(self.posts,[('/web/rsvWTransUserLoginAction.do',False)])

    def test_unexpected_form_change_never_submits(self):
        with self.assertRaises(Exception):
            self.login_with('other')
        self.assertTrue(self.guard.blocked)
        self.assertFalse(self.guard.sent)
        self.assertEqual(self.posts,[('/web/rsvWTransUserLoginAction.do',False)])


if __name__=='__main__':
    unittest.main()
