import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

class Demo(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.p = subprocess.Popen([sys.executable,'-u',str(Path(__file__).with_name('app.py')),'--port','0','--db',str(Path(directory.name)/'tests.sqlite')],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        self.addCleanup(self.stop)
        self.base = 'http://127.0.0.1:' + self.p.stdout.readline().strip().removeprefix('PORT=')
        self.token = self.p.stdout.readline().strip().removeprefix('DEMO_OPERATOR_TOKEN=')
    def stop(self):
        if self.p.poll() is None:
            self.p.terminate()
        self.p.communicate(timeout=5)
    def call(self, method, path, body=None, key=None, operator=False):
        headers = {}
        if body is not None: headers['Content-Type'] = 'application/json'
        if key: headers['Idempotency-Key'] = key
        if operator: headers['Authorization'] = 'Bearer ' + self.token
        req = Request(self.base+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        try:
            with urlopen(req,timeout=5) as r: return r.status,json.loads(r.read())
        except HTTPError as r:
            with r: return r.code,json.loads(r.read())
    def submit(self, fake=' fiction-0001 ', product='demo_credit', key='sample-0001'):
        return self.call('POST','/applications',{'fictional_key':fake,'product':product},key)
    def test_validation(self):
        self.assertEqual(self.call('GET','/health'),(200,{'ok':True}))
        self.assertEqual(self.submit(fake='INVALID')[0],400)
        self.assertEqual(self.submit(key='short')[0],400)
    def test_dedup_replay_and_conflict(self):
        first=self.submit()
        self.assertEqual(first[0],201)
        self.assertEqual(self.submit(fake='FICTION 0001'),(200,first[1]))
        self.assertEqual(self.submit(product='demo_account')[0],409)
        self.assertEqual(self.submit(fake='FICTION0001',key='sample-0002')[0],201)
        self.assertEqual(self.call('GET','/metrics',operator=True)[1],{'customers':1,'applications':2,'repeat_customers':1,'missing_or_mismatched_history':0})
    def test_operator_and_history(self):
        path='/applications/'+self.submit()[1]['id']
        patch=lambda s,op:self.call('PATCH',path+'/status',{'status':s},operator=op)
        self.assertEqual(self.call('GET',path)[0],403)
        self.assertEqual(self.call('GET','/metrics')[0],403)
        self.assertEqual(patch('in_review',False)[0],403)
        self.assertEqual(patch('approved',True)[0],409)
        for status in ('in_review','in_review','approved'):
            self.assertEqual(patch(status,True)[1]['status'],status)
        self.assertEqual(patch('rejected',True)[0],409)
        self.assertEqual([x['status'] for x in self.call('GET',path+'/history',operator=True)[1]],['submitted','in_review','approved'])
    def test_concurrent_replays(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows=list(pool.map(lambda _:self.submit(),range(4)))
        self.assertEqual(sorted(s for s,_ in rows),[200,200,200,201])
        self.assertEqual(len({r['id'] for _,r in rows}),1)

if __name__=='__main__':
    unittest.main()
