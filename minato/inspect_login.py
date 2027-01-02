"""Single read-only login check. Never print credentials, dates or response bodies."""
from datetime import date
import os
import re
import sys
from unicodedata import normalize
from urllib.parse import urljoin, urlsplit

HOME = 'https://web101.rsv.ws-scs.jp/web/'


def clean(value):
    return ''.join(normalize('NFKC',value).split())


def require(condition):
    if not condition:
        raise ValueError('unverified')


def allowed(url):
    u = urlsplit(url)
    return u.scheme == 'https' and u.netloc == 'web101.rsv.ws-scs.jp' and u.path.startswith('/web/')


def login_action(url):
    # Exact submitLogin target on the public login screen.
    return url == HOME+'rsvWUserAttestationLoginAction.do'


def validated_login_action(control):
    # The public form starts at index.jsp, but its submit handler selects
    # the authentication endpoint. Validate its wiring before filling fields.
    info = control.evaluate("""el => ({
        action: el.form.action,
        handler: el.getAttribute('onclick'),
        submit: el.form.getAttribute('onsubmit')
    })""")
    require(info['action'] == HOME+'index.jsp')
    require(info['handler'] == 'javascript:submitLogin(document.form1,gRsvWUserAttestationLoginAction, event);')
    require(info['submit'] == 'return false;')
    return HOME+'rsvWUserAttestationLoginAction.do'


def parse_date(text):
    value = re.sub(r'\([月火水木金土日](?:曜(?:日)?)?\)', '', clean(text))
    m = re.fullmatch(r'(\d{1,2})月(\d{1,2})日(\d{4})年', value)
    if m:
        month, day, year = map(int, m.groups())
    else:
        m = re.fullmatch(r'(\d{4})年(\d{1,2})月(\d{1,2})日',value)
        require(m)
        year, month, day = map(int, m.groups())
    return date(year, month, day)


def one(locator):
    require(locator.count()==1 and locator.is_visible())
    return locator


def matching_button(scope, name):
    return scope.get_by_role('button',name=re.compile(r'^[^ぁ-龯A-Za-z0-9]*'+re.escape(name)+r'\s*$'))


def button(scope, name):
    return one(matching_button(scope,name))


def heading(page, name):
    page.get_by_role('heading',name=re.compile('^'+name)).first.wait_for(state='visible')
    require(allowed(page.url))
    button(page,'ログアウト')


def session_diagnostic(page, guard):
    """Classify failure locally. Never return page text or credentials."""
    if not allowed(page.url):
        return 'UNEXPECTED_SESSION_ORIGIN'
    if guard.auth_status in (401,403,429):
        return 'AUTH_HTTP_DENIED'
    if guard.auth_status is not None and guard.auth_status >= 500:
        return 'AUTH_SERVICE_ERROR'
    try:
        # Only use visible messages; do not read values, screenshots, or response bodies.
        body = page.locator('body').inner_text(timeout=2000)
        if re.search(r'認証コード|ワンタイムパスワード|二段階認証|二要素認証|多要素認証',body):
            return 'ADDITIONAL_AUTH_SCREEN'
        if re.search(r'ロボットではありません|人間であることを確認|CAPTCHA|ロボット認証',body,re.I):
            return 'VERIFICATION_SCREEN'
        if re.search(r'(?:利用者番号|パスワード).{0,30}(?:誤り|間違|正しく|一致しません)',body):
            return 'LOGIN_INPUT_MESSAGE'
        if page.get_by_role('heading',name='有効期限切れ事後メッセージ',exact=True).filter(visible=True).count():
            return 'EXPIRY_NOTICE'
        if page.locator('#login #userId, #login #password').filter(visible=True).count():
            return 'LOGIN_FORM_REMAINS'
        if matching_button(page,'ログアウト').filter(visible=True).count()==1:
            return 'SESSION_LOGOUT_VISIBLE'
        if page.get_by_text('ログアウト',exact=True).filter(visible=True).count():
            return 'LOGOUT_CONTROL_UNRECOGNIZED'
    except Exception:
        return 'SESSION_SCREEN_UNREADABLE'
    return 'SESSION_SCREEN_UNRECOGNIZED'


def widget_origin(url):
    u = urlsplit(url)
    if (u.scheme == 'https' and u.netloc in ('www.google.com','recaptcha.google.com','www.gstatic.com')
            and u.path.startswith('/recaptcha/') and '%' not in u.path
            and '..' not in u.path and chr(92) not in u.path):
        return u.netloc
    return None


def widget_request(req, page):
    """Let the site's own widget load. Never submit a form to a third party."""
    host = widget_origin(req.url)
    if not host:
        return False
    frame = req.frame
    main = page.main_frame
    if frame == main:
        return (allowed(main.url) and req.method == 'GET' and not req.is_navigation_request()
                and req.resource_type == 'script' and host in ('www.google.com','www.gstatic.com'))
    if frame.parent_frame != main or not allowed(main.url):
        return False
    if req.is_navigation_request():
        return (req.method == 'GET' and req.resource_type == 'document'
                and host in ('www.google.com','recaptcha.google.com'))
    if widget_origin(frame.url) not in ('www.google.com','recaptcha.google.com'):
        return False
    if req.method == 'GET':
        return req.resource_type in ('script','stylesheet','image','font','xhr','fetch','other')
    return (req.method == 'POST' and host == 'www.google.com'
            and req.resource_type in ('xhr','fetch') and widget_origin(frame.url) == host)


def wait_for_widget(page, guard):
    # Only wait for the public frame to load. Never interact with a challenge.
    if page.locator('script[src*="/recaptcha/"],iframe[src*="/recaptcha/"]').count():
        guard.step = 'CHECK_WIDGET'
        def anchor(f):
            return (f.parent_frame == page.main_frame and
                    widget_origin(f.url) in ('www.google.com','recaptcha.google.com') and
                    urlsplit(f.url).path.endswith('/anchor'))
        frame = next((f for f in page.frames if anchor(f)), None)
        if frame is None:
            frame = page.wait_for_event('framenavigated', predicate=anchor)
        frame.wait_for_load_state('domcontentloaded')
        require(guard.widget_loaded and not guard.blocked)


class ReadOnly:
    """Allow one credential-free login page transition, then one authentication."""
    def __init__(self, page):
        self.page = page
        self.action = None
        self.sent = False
        self.blocked = False
        self.step = 'HOME'
        self.reason = None
        self.auth_status = None
        self.widget_loaded = False
        self.denied_resource = None

    def arm(self, action):
        require(login_action(action) and not self.sent and not self.blocked)
        self.step = 'FORM'
        self.action = action

    def stop(self, route, reason):
        self.blocked = True
        self.reason = self.reason or reason
        return route.abort()

    def intercept(self, route):
        req = route.request
        if widget_origin(req.url):
            try:
                if self.blocked or not widget_request(req,self.page):
                    # Keep denying the request. After a portal response a rejected
                    # subresource alone says nothing about the resulting session.
                    if (not self.blocked and self.sent and self.step == 'CHECK_SESSION'
                            and not req.is_navigation_request()):
                        kind = req.resource_type
                        self.denied_resource = ('WIDGET_' + kind.upper() + '_BLOCKED'
                            if kind in ('xhr','fetch','image','script','stylesheet','ping','other')
                            else 'WIDGET_RESOURCE_BLOCKED')
                        return route.abort()
                    return self.stop(route,'WIDGET_REQUEST_DENIED')
                response = route.fetch(max_redirects=0,timeout=12000)
                if not 200 <= response.status < 300:
                    return self.stop(route,'WIDGET_UNAVAILABLE')
                if req.is_navigation_request() and urlsplit(req.url).path.endswith('/anchor'):
                    self.widget_loaded = True
                return route.fulfill(response=response)
            except Exception:
                return self.stop(route,'WIDGET_UNAVAILABLE')
        read = req.method in ('GET', 'HEAD')
        if read:
            # From the first keystroke until the one POST, reject a form
            # changing to a URL submission, even on the same origin.
            if self.step in ('FILL','FORM') and (req.is_navigation_request() or urlsplit(req.url).query):
                return self.stop(route,'UNEXPECTED_READ')
            if not allowed(req.url):
                return route.abort()
        elif (not self.blocked and not self.sent and req.method == 'POST'
              and allowed(req.url) and req.is_navigation_request()
              and req.frame == self.page.main_frame):
            if (self.step == 'OPEN_FORM' and self.action is None
                    and req.url == HOME+'rsvWTransUserLoginAction.do'):
                self.widget_loaded = False
                self.step = 'WAIT_FORM'
            elif self.step == 'FORM' and req.url == self.action:
                self.sent = True
                self.action = None
                self.step = 'AUTH_REQUEST'
            else:
                return self.stop(route,'TARGET_BLOCKED')
        else:
            return self.stop(route,'METHOD_BLOCKED')
        # Inspect redirection before the browser follows it. Do not resend credentials.
        try:
            response = route.fetch(max_redirects=0, timeout=12000)
            url = req.url
            method = req.method
            # A browser follows an entire 3xx chain outside of Playwright routing.
            # Resolve each hop ourselves with the same cookie jar and no POST body.
            for _ in range(6):
                if not (300 <= response.status < 400) or response.status == 304:
                    if not read and self.step == 'AUTH_REQUEST':
                        self.auth_status = response.status
                        self.step = 'CHECK_SESSION'
                    return route.fulfill(response=response)
                location = response.headers.get('location')
                safe = (301,302,303) if method == 'POST' else (301,302,303,307,308)
                require(response.status in safe and location and '\\' not in location)
                url = urljoin(url, location)
                require(allowed(url))
                method = 'HEAD' if method == 'HEAD' else 'GET'
                response = self.page.context.request.fetch(
                    url, method=method, max_redirects=0, timeout=12000)
            raise ValueError('too many redirects')
        except Exception:
            return self.stop(route,'NAVIGATION_FAILED' if req.is_navigation_request() else 'RESOURCE_FAILED')

    def verify(self):
        require(self.sent and not self.blocked)


def login(page, user, password, guard=None):
    require(user and password)
    page.goto(HOME,wait_until='domcontentloaded')
    require(allowed(page.url))
    if guard:
        guard.step = 'OPEN_FORM'
    page.locator('#btn-login').click()
    container = page.locator('#login')
    container.wait_for(state='visible')
    require(allowed(page.url))
    if guard:
        guard.step = 'CHECK_FORM'
        require(not guard.blocked)
    container.locator('input#userId[type=tel]').wait_for(state='visible')
    uid = one(container.locator('input#userId[type=tel]'))
    pwd = one(container.locator('input#password[type=password]'))
    go = one(container.locator('button#btn-go[type=submit]'))
    require(re.fullmatch('[0-9]+',user))
    require('ログイン' in go.inner_text())
    # The visible login form must submit via POST to this service.
    require(go.evaluate('''el => el.form && el.form.method.toLowerCase() === "post"
        && !el.hasAttribute("formmethod") && !el.hasAttribute("formaction")'''))
    action = go.evaluate("el => el.form.action")
    require(allowed(action))
    if guard:
        action = validated_login_action(go)
    for field in (uid, pwd):
        require(field.evaluate("el => el.form && el.form === document.querySelector('#login #btn-go').form"))
    if guard:
        wait_for_widget(page,guard)
        require(not guard.blocked)
        guard.step = 'FILL'
    uid.fill(user)
    pwd.fill(password)
    if guard:
        guard.arm(action)
    try:
        go.click()
        matching_button(page,'ログアウト').wait_for(state='visible')
        button(page,'ログアウト')
        require(allowed(page.url))
        if guard:
            require(guard.auth_status is not None and 200 <= guard.auth_status < 300)
            require(session_diagnostic(page,guard) == 'SESSION_LOGOUT_VISIBLE')
    except Exception:
        if guard and guard.step == 'CHECK_SESSION' and not guard.blocked:
            guard.reason = session_diagnostic(page,guard)
        raise


def reservations(page, guard=None):
    # Only the labelled list navigation is used. Never select cancellation
    # controls or submit any application. Unknown screens fail closed.
    if guard:
        guard.step = 'READ_LIST_MENU'
    page.get_by_role('link',name=re.compile('^予約(?:[^ぁ-龯]*)$')).click()
    if guard:
        guard.step = 'READ_LIST_LINK'
    link = page.get_by_text('予約の確認・取消',exact=True).filter(visible=True)
    link.wait_for(state='visible')
    one(link).click()
    if guard:
        guard.step = 'READ_LIST_SCREEN'
    heading(page,'予約受付一覧')
    if guard:
        guard.verify()
        guard.step = 'READ_LIST_DATA'
    # An unknown empty state or incomplete list must not imply availability.
    for phrase in ('次へ','次のページ','さらに表示','読み込み中'):
        require(not page.get_by_text(phrase,exact=True).filter(visible=True).count())
    tables = page.locator('table:visible').filter(has_text='予約番号')
    if not tables.count():
        require(page.get_by_text(re.compile(r'^予約(?:情報|受付|データ)?(?:は|が)ありません。?$')).filter(visible=True).count()==1)
        return set()
    table = one(tables)
    rows = table.locator('tr:visible').all()
    require(rows)
    headers = [clean(h.inner_text()) for h in rows[0].locator('th,td').all()]
    require(headers[:3] == ['予約番号','利用日','時間'] and len(rows)>1)
    out=set()
    for row in rows[1:]:
        columns = row.locator('th,td').all()
        require(len(columns)==len(headers) and clean(columns[0].inner_text()).isdigit())
        out.add(parse_date(columns[1].inner_text()))
    return out



def permitted(env):
    return (env.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
            and env.get('GITHUB_REPOSITORY_ID') == '1469723374'
            and env.get('GITHUB_REF') == 'refs/heads/main'
            and env.get('GITHUB_RUN_ATTEMPT') == '1'
            and env.get('GITHUB_ACTOR') == env.get('GITHUB_REPOSITORY_OWNER')
            and bool(env.get('GITHUB_ACTOR')))


def check():
    require(permitted(os.environ))
    # A manual read check does not submit an application. Booking hours
    # must be enforced separately in the reservation path.
    user = os.environ.pop('MINATO_USER', '')
    password = os.environ.pop('MINATO_PASSWORD', '')
    if not user or not password:
        return 'NOT_CONFIGURED'
    from playwright.sync_api import sync_playwright
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel='chrome',headless=True,chromium_sandbox=True)
        try:
            ctx = browser.new_context(locale='ja-JP',timezone_id='Asia/Tokyo',
                                      accept_downloads=False,service_workers='block')
            page = ctx.new_page()
            guard = ReadOnly(page)
            ctx.route('**/*', guard.intercept)
            page.set_default_timeout(12000)
            try:
                login(page,user,password,guard)
                guard.verify()
                guard.step = 'READ_LIST'
                reservations(page,guard)
                guard.step = 'FINAL_CHECK'
                ctx.close()
                guard.verify()
            except Exception:
                # Fixed labels only. No URLs, fields, server text or exception details.
                if guard.denied_resource:
                    print('Blocked resource:',guard.denied_resource)
                print('Verification step:',guard.step,guard.reason or 'NOT_CONFIRMED')
                return 'LIST_UNVERIFIED' if guard.step.startswith('READ_LIST') else 'UNVERIFIED'
            return 'OK'
        finally:
            browser.close()


if __name__ == '__main__':
    try:
        result = check()
    except Exception:
        result = 'UNVERIFIED'
    print('Login and reservation list:',result)
    sys.exit(0 if result == 'OK' else 1)
