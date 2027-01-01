from pathlib import Path
import subprocess, unittest, re
import yaml

ROOT=Path(__file__).resolve().parents[2]
class WorkflowTest(unittest.TestCase):
    def workflows(self):
        for p in sorted((ROOT/'.github/workflows').glob('minato-*.yml')):
            yield p.name, yaml.load(p.read_text(),Loader=yaml.BaseLoader)
    def test_structure_and_shell(self):
        for name, y in self.workflows():
            job = next(iter(y['jobs'].values()))
            self.assertEqual(job['environment']['deployment'],'false')
            self.assertIn('minato-reservations',job['environment']['name'])
            for step in job['steps']:
                if 'run' in step:
                    script=re.sub(r'\$\{\{.*?\}\}','false',step['run'])
                    subprocess.run(['bash','-n'],input=script,check=True,text=True)
                if 'MINATO_PASSWORD' in step.get('env',{}):
                    guards=step.get('if','')+job['if']
                    self.assertIn('refs/heads/main',guards)
                    self.assertIn('github.run_attempt',guards)
                    self.assertNotIn('LINE_CHANNEL_ACCESS_TOKEN',step['env'])
                    if 'live' in step['run']:
                        self.assertIn('schedule',guards)
                        self.assertIn('live',guards)
                        self.assertNotIn('workflow_dispatch',y['on'].keys() if name.endswith('opening.yml') else [])
                    else:
                        self.assertNotIn('MINATO_PG_PASS',step['env'])
                        self.assertIn('inspect',step['run'])

    def test_opening_and_original_schedule(self):
        flows=dict(self.workflows())
        self.assertEqual(flows['minato-opening.yml']['on']['schedule'][0]['cron'],'45 19 * * *')
        self.assertEqual(flows['minato-check.yml']['on']['schedule'][0]['cron'],'3,8,13,18,23,28,33,38,43,48,53,58 * * * *')
        self.assertEqual(list(flows['minato-login-check.yml']['on']),['workflow_dispatch'])

if __name__=='__main__':
    unittest.main()
