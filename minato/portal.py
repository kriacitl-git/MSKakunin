"""Select one matching row and verify the displayed details."""
import re
from inspect_login import HOME, allowed, button, heading, login, one, parse_date, reservations
from policy import SEARCH, clean, require

QUESTION = '予約申込処理を行います。よろしいですか?'


def interval(value):
    t = clean(value).replace('時',':').replace('分','')
    m = re.fullmatch(r'(\d{1,2}):(\d\d)[~〜–-](\d{1,2}):(\d\d)',t)
    require(m)
    h1,m1,h2,m2 = map(int,m.groups())
    return f'{h1:02}:{m1:02}', f'{h2:02}:{m2:02}'


def label_field(table, label):
    rows = [r for r in table.locator('tr:visible').all()
            if clean(r.locator('th,td').first.inner_text()).replace('(必須)','').removesuffix('必須')==label]
    require(len(rows)==1)
    return one(rows[0].locator('td:visible').last)


def exact_option(select, name):
    opts = [o for o in select.locator('option').all() if clean(o.text_content())==name]
    require(len(opts)==1 and opts[0].is_enabled())
    select.select_option(label=opts[0].text_content().strip())
    require(clean(select.locator('option:checked').text_content())==name)


def find_slot(page, target):
    page.locator('#nav-home').click()
    page.locator('#bname').wait_for(state='visible')
    require(allowed(page.url))
    exact_option(page.locator('#bname'),target.building)
    exact_option(page.locator('#purpose'),SEARCH)
    if not page.locator('#daystart').is_visible():
        page.locator('#collapse-when').click()
    page.locator('#daystart').fill(str(target.day))
    page.locator('#days').select_option(label='1日')
    for box in page.locator('#day-check-area input[type=checkbox],#timezone-check-area input[type=checkbox]').all():
        if box.is_checked():
            box.uncheck()
    require(not page.locator('#day-check-area input:checked,#timezone-check-area input:checked').count())
    require(page.locator('#daystart').input_value()==str(target.day))
    page.locator('#btn-go').click()
    page.get_by_role('link',name='日付順',exact=True).click()
    page.locator('#unreserved-list tr:visible').first.wait_for(state='visible')
    heading(page,'空き状況')
    require(SEARCH in clean(page.locator('#searchCondition').inner_text()))
    matches = []
    for row in page.locator('#unreserved-list tr:visible').all():
        cols = row.locator('td:visible').all()
        if len(cols)==4 and clean(cols[0].inner_text())==target.building and clean(cols[1].inner_text())==target.room:
            if interval(cols[2].inner_text()) == (target.start,target.end):
                matches.append(row)
    require(len(matches)==1)
    button(matches[0],'予約').click()
    heading(page,'予約内容確認')


def detail(page, target, complete=False):
    heading(page,'予約完了' if complete else '予約内容確認')
    lines = [clean(s) for s in page.locator('body').inner_text().splitlines() if re.match(r'No[.]\d',clean(s))]
    prefix = 'No.1'+target.building
    require(len(lines)==1 and lines[0].startswith(prefix))
    require(parse_date(lines[0][len(prefix):])==target.day)
    table = one(page.locator('table:visible').filter(has_text='利用目的'))
    require(clean(label_field(table,'施設').inner_text()) == target.room)
    t = label_field(table,'時間' if complete else '利用時間').inner_text()
    require(interval(t)==(target.start,target.end))
    return table


def prepare(page, target):
    table = detail(page,target)
    purpose = one(label_field(table,'利用目的').locator('select:visible'))
    exact_option(purpose, target.purpose)
    count = one(label_field(table,'利用人数').locator('input:visible'))
    count.fill(str(target.people))
    count.blur()
    verify(page,target)


def verify(page, target):
    table = detail(page,target)
    select = one(label_field(table,'利用目的').locator('select:visible'))
    require(select.is_enabled() and clean(select.locator('option:checked').text_content())==target.purpose)
    count = one(label_field(table,'利用人数').locator('input:visible'))
    require(count.is_enabled() and count.input_value()==str(target.people))
    require(target.category == '学校' and '全面' in target.room)
    # School hire only. Neither equipment nor payment belongs in this transaction.
    require(not re.search(r'設備予約へ|支払方法|決済|備品追加|追加設備',clean(page.locator('body').inner_text())))
    require(page.locator('select:visible').count()==1)
    require(not page.locator('input[type=checkbox]:visible').count())
    return button(page,'予約')


def submit(page,target,guard):
    accepted = []
    def answer(dialog):
        if (not accepted and allowed(page.url) and dialog.type=='confirm'
                and clean(dialog.message)==QUESTION and guard()):
            accepted.append(True)
            dialog.accept()
        else:
            dialog.dismiss()
    page.on('dialog',answer)
    try:
        submit_button = verify(page,target)
        require(guard())
        submit_button.click()
        require(len(accepted)==1)
        table = detail(page,target,complete=True)
        require(re.fullmatch('[0-9]+',clean(label_field(table,'予約番号').inner_text())))
        require(clean(label_field(table,'利用目的').inner_text())==target.purpose)
        require(clean(label_field(table,'利用人数').inner_text())==str(target.people)+'人')
    finally:
        page.remove_listener('dialog',answer)
