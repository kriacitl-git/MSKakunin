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


def button(scope, name):
    return one(scope.get_by_role('button',name=re.compile(r'^[^ぁ-龯A-Za-z0-9]*'+re.escape(name)+r'\s*$')))


def heading(page, name):
    page.get_by_role('heading',name=re.compile('^'+name)).first.wait_for(state='visible')
    require(allowed(page.url))
    button(page,'ログアウト')


class ReadOnly:
    """Allow one form submission in the main frame, then only reads."""
    def __init__(self, page):
        self.page = page
        self.action = None
        self.sent = False
        self.blocked = False

    def arm(self, action):
        require(allowed(action) and not self.sent and not self.blocked)
        self.action = action

    def intercept(self, route):
        req = route.request
        read = req.method in ('GET', 'HEAD')
        if read:
            if not allowed(req.url):
                return route.abort()
        elif (not self.blocked and not self.sent and req.method == 'POST'
              and req.url == self.action and allowed(req.url)
              and req.is_navigation_request() and req.frame == self.page.main_frame):
            self.sent = True
            self.action = None
        else:
            self.blocked = True
            return route.abort()
        # Inspect redirection before the browser follows it. Do not resend credentials.
        try:
            response = route.fetch(max_redirects=0, timeout=12000)
            url = req.url
            method = req.method
            # A browser follows an entire 3xx chain outside of Playwright routing.
            # Resolve each hop ourselves with the same cookie jar and no POST body.
            for _ in range(6):
                if not (300 <= response.status < 400) or response.status == 304:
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
            self.blocked = True
            return route.abort()

    def verify(self):
        require(self.sent and not self.blocked)


def login(page, user, password, guard=None):
    require(user and password)
    page.goto(HOME,wait_until='domcontentloaded')
    require(allowed(page.url))
    page.locator('#btn-login').click()
    container = page.locator('#login')
    container.wait_for(state='visible')
    require(allowed(page.url))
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
    for field in (uid, pwd):
        require(field.evaluate("el => el.form && el.form === document.querySelector('#login #btn-go').form"))
    uid.fill(user)
    pwd.fill(password)
    if guard:
        guard.arm(action)
    go.click()
    page.get_by_role('button',name='ログアウト',exact=True).wait_for(state='visible')
    require(allowed(page.url))


def reservations(page):
    page.get_by_role('link',name=re.compile('^予約(?:[^ぁ-龯]*)$')).click()
    page.get_by_text('予約の確認・取消',exact=True).click()
    heading(page,'予約受付一覧')
    # An unknown empty state or incomplete list must not imply availability.
    for phrase in ('次へ','次のページ','さらに表示','読み込み中'):
        require(not page.get_by_text(phrase,exact=True).filter(visible=True).count())
    tables = page.locator('table:visible').filter(has_text='予約番号')
    if not tables.count():
        require(page.get_by_text(re.compile(r'^予約(?:情報|受付|データ)?(?:は|が)ありません。?$')).filter(visible=True).count()==1)
        return set()
    table = one(tables)
    rows = table.locator('tr:visible').all()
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
            login(page,user,password,guard)
            guard.verify()
            try:
                reservations(page)
            except Exception:
                # Sign-in was confirmed. Do not expose page contents or exceptions.
                return 'LIST_UNVERIFIED'
            ctx.close()
            guard.verify()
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
