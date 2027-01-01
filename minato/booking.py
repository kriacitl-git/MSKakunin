"""One attempt per eligible day. No credential or response content in logs."""
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from policy import candidates, now, fresh, usable, opening, wait_until, require
import portal


def gate(target, ticket, action):
    day = target.day
    slot = uuid.uuid5(uuid.NAMESPACE_URL, repr((day.isoformat(),target.building,target.room,target.start,target.end)))
    # Pooler account can only execute this function. Do not use a service key.
    host, user = os.environ['MINATO_PG_HOST'], os.environ['MINATO_PG_USER']
    require(re.fullmatch(r'[a-z0-9-]+\.pooler\.supabase\.com', host))
    require(re.fullmatch(r'minato_runner\.[a-z0-9]+',user))
    env = {'PGHOST':host,'PGPORT':'5432','PGUSER':user,'PGDATABASE':'postgres',
           'PGPASSWORD':os.environ['MINATO_PG_PASS'],'PGCONNECT_TIMEOUT':'8',
           'PGSSLMODE':'verify-full','PGSSLROOTCERT':'/etc/ssl/certs/ca-certificates.crt',
           'PGOPTIONS':'-c statement_timeout=5000','PATH':os.defpath}
    query = "select minato_ops.check_day(:'day'::date, :'slot'::uuid, :'ticket'::uuid, :'action');"
    result = subprocess.run(['psql','-XAtqw','-v','ON_ERROR_STOP=1','-v',f'day={day}','-v',f'slot={slot}',
                             '-v',f'ticket={ticket}','-v',f'action={action}'],
                            env=env,input=query,timeout=13,text=True,capture_output=True,check=True)
    value = result.stdout.strip()
    require(value in ('go','skip','halt'))
    return value


def transact(page, target, data, rpc, ticket, clock):
    def valid():
        at = clock()
        return fresh(data,at) and usable(target.day,target.category,at)
    require(valid())
    if target.day in portal.reservations(page):
        require(rpc(target,ticket,'existing')=='go')
        return 'existing'
    try:
        portal.find_slot(page,target)
        portal.prepare(page,target)
    except Exception:
        # No submission was attempted. Exclude only this slot if still signed in.
        portal.button(page,'ログアウト')
        require(rpc(target,ticket,'miss')=='go')
        return 'miss'
    require(valid() and rpc(target,ticket,'send')=='go')
    portal.submit(page,target,valid)
    require(rpc(target,ticket,'confirmed')=='go')
    return 'confirmed'


def attempt(page, data, choices, rpc=gate, clock=now):
    for target in choices:
        require(target.category == '学校')
        require(fresh(data,clock()) and usable(target.day,target.category,clock()))
        ticket = uuid.uuid4()
        state = rpc(target,ticket,'claim')
        if state=='skip':
            continue
        if state=='halt':
            return 'locked'
        require(state=='go')
        try:
            portal.login(page,os.environ['MINATO_USER'],os.environ['MINATO_PASSWORD'])
            return transact(page,target,data,rpc,ticket,clock)
        except Exception:
            # Even if the process or DB dies here, checking/sent blocks any replay.
            try:
                rpc(target,ticket,'review')
            except Exception:
                pass
            return 'review'
    return 'none'


def start_browser(data, choices, wake):
    from playwright.sync_api import sync_playwright
    # Do not pass secrets to the browser or driver child environments.
    env = {k:os.environ.pop(k) for k in tuple(os.environ) if k.startswith('MINATO_') or k.startswith('GITHUB_')}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome',headless=True)
            ctx = browser.new_context(locale='ja-JP',timezone_id='Asia/Tokyo',
                                      accept_downloads=False,service_workers='block')
            ctx.route('**/*',lambda route: route.continue_() if portal.allowed(route.request.url) else route.abort())
            page = ctx.new_page()
            page.set_default_timeout(9000)
            os.environ.update(env)
            try:
                if wake:
                    wait_until(wake,now,time.sleep)
                at = now()
                if wake or at.hour == 5:
                    print('Opening offset (s):',round((at-opening(at.date())).total_seconds(),3))
                require(fresh(data,now()))
                return attempt(page,data,choices)
            finally:
                browser.close()
    finally:
        os.environ.update(env)


def workflow_allowed(env):
    return (env.get('GITHUB_EVENT_NAME')=='schedule' and env.get('GITHUB_REF')=='refs/heads/main'
            and env.get('GITHUB_RUN_ATTEMPT')=='1' and env.get('MINATO_MODE')=='live'
            and env.get('MINATO_APPROVED')=='reservation-and-terms-verified')


def begin(path, mode, morning=False):
    require(mode in ('preview','live'))
    if mode=='live':
        require(workflow_allowed(os.environ))
        require(all(os.environ.get(k) for k in ('MINATO_USER','MINATO_PASSWORD','MINATO_PG_PASS','MINATO_PG_USER','MINATO_PG_HOST')))
    data = json.loads(Path(path).read_bytes())
    config = json.loads(os.environ['MINATO_RULES'])
    at = now()
    wake = opening(at.date()) if morning and at.hour==4 else None
    when = wake or at
    if when.hour < 5:
        return 'night'
    choices = candidates(data,config,when)
    if mode=='preview':
        return 'matched' if choices else 'none'
    if mode=='live' and not choices:
        if not wake:
            return 'none'
        # The last minute can include a cancellation. One fresh snapshot at opening.
        wait_until(wake,now,time.sleep)
        return 'rescan'
    return start_browser(data,choices,wake)


if __name__=='__main__':
    try:
        mode = sys.argv[1]
        if mode == 'warm':
            at = now()
            require(at.hour in (4,5) and (at.hour==5 or at.minute >= 40))
            wait_until(opening(at.date())-timedelta(seconds=100),now,time.sleep)
            result = 'warm'
        else:
            result = begin(sys.argv[2],mode,sys.argv[3:]==['--morning'])
    except Exception:
        result = 'stopped'
    print('Reservation:',result)
    if result=='rescan':
        sys.exit(3)
    if result in {'review','stopped','locked'}:
        sys.exit(1)
