import sys, os, unittest, json, tempfile
from unittest.mock import patch, Mock
from datetime import datetime, timedelta, date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import booking
import policy as p

AT = datetime(2038,1,4,5,tzinfo=p.JST)
RULE = dict(building='架空小学校',room='体育館全面（休日）',category='学校',
            weekdays=[6,7],times=[['12:00','18:00'],['18:00','21:00']])
CONFIG = {'from':'2038-01-01','until':'2038-01-31','exclude':[],
          'purpose':'模擬種目','people':12,'people_6h':16,'rules':[RULE]}


def slot(day='2038-01-09', rule=RULE, hours=None):
    start,end = hours or rule['times'][0]
    return {'施設名':rule['building'],'施設・区分':rule['building']+'・'+rule['room'],
            '施設種別':rule['category'],'開始':start,'終了':end,'地区':'赤坂','日付':day,'祝日':False}


def scan(*rows, at=AT):
    groups={d:{cat:{'状態':'空きなし','件数':0} for cat in p.TYPES} for d in p.DISTRICTS}
    for r in rows:
        c=groups[r['地区']][r['施設種別']]
        c['状態']='空きあり'
        c['件数']+=1
    return {'検索開始日時':(at-timedelta(seconds=110)).isoformat(),'確認日時':(at-timedelta(seconds=80)).isoformat(),
            '対象条件':{'purpose':'バドミントン','day_codes':list('12345679')},'地区別':groups,'空き枠':rows,'エラー':[]}


class Cases(unittest.TestCase):
    def test_opening_refresh_when_nothing_available(self):
        env=dict(GITHUB_EVENT_NAME='schedule',GITHUB_REF='refs/heads/main',GITHUB_RUN_ATTEMPT='1',
                 MINATO_MODE='live',MINATO_APPROVED='reservation-and-terms-verified',
                 MINATO_RULES=json.dumps(CONFIG),MINATO_USER='00000000',MINATO_PASSWORD='fixture',
                 MINATO_PG_PASS='fixture',MINATO_PG_USER='fixture',MINATO_PG_HOST='fixture')
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,env), \
                patch.object(booking,'now',return_value=AT-timedelta(seconds=55)), \
                patch.object(booking,'wait_until') as wait, patch.object(booking,'start_browser') as browser:
            f=Path(folder)/'scan.json'
            f.write_text(json.dumps(scan()))
            self.assertEqual(booking.begin(f,'live',True),'rescan')
            self.assertEqual(wait.call_args.args[0],AT)
            browser.assert_not_called()
            f.write_text(json.dumps(scan(slot())))
            self.assertEqual(booking.begin(f,'live',False),'night')
            browser.assert_not_called()
            booking.begin(f,'live',True)
            self.assertEqual(browser.call_args.args[-1],AT)

    def test_boundary_school(self):
        self.assertFalse(p.usable(date(2038,1,8),'学校',AT))
        self.assertTrue(p.usable(date(2038,1,9),'学校',AT))

    def test_no_plaza_even_when_listed(self):
        rule=dict(RULE,category='いきいきプラザ',building='架空いきいきプラザ')
        self.assertFalse(p.candidates(scan(slot(rule=rule)),dict(CONFIG,rules=[rule]),AT))
        self.assertFalse(p.usable(date(2038,1,18),'いきいきプラザ',AT))

    def test_startup_and_opening(self):
        start=AT-timedelta(seconds=86.125)
        clock=[start]
        def sleep(t):
            clock[0]+=timedelta(seconds=t)
        self.assertFalse(p.usable(date(2038,1,9),'学校',start))
        p.wait_until(p.opening(start.date()),lambda:clock[0],sleep)
        self.assertEqual(clock[0],AT)
        self.assertTrue(p.usable(date(2038,1,9),'学校',clock[0]))

    def test_midnight_across_year(self):
        t=datetime(2037,12,31,23,59,tzinfo=p.JST)
        self.assertTrue(p.usable(date(2038,1,5),'学校',t))
        self.assertFalse(p.usable(date(2038,1,5),'学校',t+timedelta(minutes=1)))

    def test_excluded(self):
        self.assertFalse(p.candidates(scan(slot()),dict(CONFIG,exclude=['2038-01-09']),AT))

    def test_weekday(self):
        r=dict(RULE,room='体育館全面（平日）',weekdays=[3],times=[['19:00','21:00'],['13:00','17:00']])
        s=scan(slot('2038-01-13',r),slot('2038-01-13',r,r['times'][1]))
        matches=p.candidates(s,dict(CONFIG,rules=[r]),AT)
        self.assertEqual([(x.start,x.people) for x in matches],[('19:00',12)])

    def test_priority(self):
        second=dict(RULE,building='架空第二小学校')
        s=scan(slot(rule=second),slot(hours=RULE['times'][1]),slot())
        self.assertEqual([(x.building,x.people) for x in p.candidates(s,dict(CONFIG,rules=[RULE,second]),AT)],
                         [(RULE['building'],16),(RULE['building'],12),(second['building'],16)])

    def test_reject_incomplete(self):
        for field,value in [('エラー',[{}]),('地区別',{}),('対象条件',{}),('確認日時',AT.replace(hour=6).isoformat())]:
            s=scan(slot())
            s[field]=value
            with self.assertRaises((ValueError, KeyError)):
                p.candidates(s,CONFIG,AT)
        with self.assertRaises(ValueError):
            p.candidates(scan(slot()),CONFIG,AT+timedelta(minutes=4))

    def test_private_purpose_required(self):
        self.assertEqual(p.candidates(scan(slot()),CONFIG,AT)[0].purpose,'模擬種目')
        for bad in [None, '', p.SEARCH, '  ']:
            with self.assertRaises(ValueError):
                p.candidates(scan(slot()),dict(CONFIG,purpose=bad),AT)
        with self.assertRaises(KeyError):
            p.candidates(scan(slot()),{k:v for k,v in CONFIG.items() if k!='purpose'},AT)

    def test_no_half(self):
        rule=dict(RULE,room='体育館半面Ａ（休日）')
        self.assertFalse(p.candidates(scan(slot(rule=rule)),dict(CONFIG,rules=[rule]),AT))

    def test_duplicate_or_ambiguous(self):
        with self.assertRaises(ValueError):
            p.candidates(scan(slot(),slot()),CONFIG,AT)

    def test_live_gate(self):
        ok = dict(GITHUB_EVENT_NAME='schedule',GITHUB_REF='refs/heads/main',GITHUB_RUN_ATTEMPT='1',
                  MINATO_MODE='live',MINATO_APPROVED='reservation-and-terms-verified')
        self.assertTrue(booking.workflow_allowed(ok))
        for k in ok:
            self.assertFalse(booking.workflow_allowed({**ok,k:'not-set'}))


@patch.dict(os.environ,MINATO_USER='fixture',MINATO_PASSWORD='fixture')
class Attempt(unittest.TestCase):
    def setUp(self):
        self.data=scan(slot(),slot('2038-01-10'))
        self.targets=p.candidates(self.data,CONFIG,AT)
        self.portal=Mock()
        self.portal.reservations.return_value=set()
        ctx=patch.object(booking,'portal',self.portal)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.calls=[]
        self.states={}
        self.busy=set()
        self.clock=AT

    def guard(self,target,ticket,act):
        day=target.day
        self.calls.append(act)
        if act=='claim':
            if any(st in ('checking','sent','review') for st in self.states.values()):
                return 'halt'
            if day in self.busy or day in self.states:
                return 'skip'
            self.states[day]='checking'
        elif act=='send' and day in self.busy:
            return 'halt'
        else:
            self.states[day]=act
        return 'go'

    def invoke(self):
        return booking.attempt(None,self.data,self.targets,self.guard,lambda:self.clock)

    def test_two_invocations_one_day(self):
        self.targets=self.targets[:1]
        self.assertEqual(self.invoke(),'confirmed')
        self.assertEqual(self.invoke(),'none')
        self.portal.submit.assert_called_once()
        self.assertEqual(self.calls,['claim','send','confirmed','claim'])

    def test_existing_on_portal(self):
        self.portal.reservations.return_value={self.targets[0].day}
        self.assertEqual(self.invoke(),'existing')
        self.portal.submit.assert_not_called()

    def test_busy_locally(self):
        self.busy=set(t.day for t in self.targets)
        self.assertEqual(self.invoke(),'none')
        self.portal.login.assert_not_called()

    def test_state_changed(self):
        self.portal.prepare.side_effect=lambda _,target:self.busy.add(target.day)
        self.assertEqual(self.invoke(),'review')
        self.portal.submit.assert_not_called()

    def test_uncertain_result_locks_other_choices(self):
        self.portal.submit.side_effect=TimeoutError
        self.assertEqual(self.invoke(),'review')
        self.assertEqual(self.invoke(),'locked')
        self.portal.submit.assert_called_once()

    def test_pre_submit_miss_allows_next_day(self):
        self.portal.find_slot.side_effect=ValueError
        self.assertEqual(self.invoke(),'miss')
        self.portal.submit.assert_not_called()
        self.portal.find_slot.side_effect=None
        self.assertEqual(self.invoke(),'confirmed')
        self.portal.submit.assert_called_once()

    def test_auth_failure_no_retry(self):
        self.portal.login.side_effect=Exception('do not print any response here')
        self.assertEqual(self.invoke(),'review')
        self.assertEqual(self.invoke(),'locked')
        self.portal.login.assert_called_once()
        self.portal.submit.assert_not_called()

    def test_expired_while_checking(self):
        def advance(*args):
            self.clock+=timedelta(minutes=5)
        self.portal.find_slot.side_effect=advance
        self.assertEqual(self.invoke(),'review')
        self.portal.submit.assert_not_called()


if __name__=='__main__':
    unittest.main()
