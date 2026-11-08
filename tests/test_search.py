import os
import unittest
from unittest.mock import patch
import app as bridge
import club_search

KEY='local-fixture-secret-for-testing-only-12345'
class SearchTests(unittest.TestCase):
    def setUp(self):
        bridge.cache.clear()
        self.client=bridge.app.test_client()
        self.env=patch.dict(os.environ,{'FC27_BRIDGE_SECRET':KEY});self.env.start()
    def tearDown(self):self.env.stop()
    def get(self,path):return self.client.get(path,headers={'X-FC27-Bridge-Key':KEY})
    def test_variants(self):
        for query in ['KSG E-SPORT 974','KSG ESPORT 974','KSG 974','KSG']:
            self.assertIn('KSG',club_search.variants(query))
        for query in ['KARTEL ESPORT','KARTEL E-SPORT','KARTEL FC','KARTEL']:
            v=club_search.variants(query);self.assertIn('KARTEL',v);self.assertIn('KARTEL FC',v)
    def test_multiple_names_scopes_depth_and_limits(self):
        calls=[]
        class API:
            def __init__(self,**kw):self.kw=kw
            def get_json(self,endpoint,params):
                calls.append((endpoint,params,self.kw));return [{'clubId':1,'clubName':'KSG'},{'clubId':2,'clubName':'KSG'}]
        with patch.object(club_search,'FC27API',API):
            r=self.get('/api/search?q=KSG%20E-SPORT%20974&platform=nx')
        self.assertEqual(r.status_code,200);self.assertEqual(len(r.json['clubs']),2);self.assertTrue(r.json['ambiguous']);self.assertFalse(r.json['found'])
        self.assertLessEqual(len(calls),18);self.assertEqual({p['maxResultCount'] for _,p,_ in calls},{20,100,200});self.assertTrue(all(kw['platform']=='nx' for _,_,kw in calls))
        self.assertEqual(len({e for e,_,_ in calls}),2)
    def test_info_real_name_not_query_and_cache_isolation(self):
        class API:
            def __init__(self,**kw):pass
            def get_json(self,endpoint,params):return {params['clubIds']:{'clubId':params['clubIds'],'name':'EA exact name'}}
        with patch.object(club_search,'FC27API',API):
            for cid in ['66712','122619']:
                r=self.get('/api/club/'+cid+'/info?platform=common-gen5');self.assertEqual(r.json['clubs'][0]['id'],cid);self.assertEqual(r.json['clubs'][0]['name'],'EA exact name')
    def test_outage_never_empty_success(self):
        with patch.object(club_search,'FC27API') as api:
            api.return_value.get_json.side_effect=RuntimeError('EA offline')
            self.assertEqual(self.get('/api/search?q=KARTEL').status_code,502)
    def test_invalid_platform_id_and_unauthenticated(self):
        self.assertEqual(self.get('/api/club/abc/info').status_code,400)
        self.assertEqual(self.get('/api/search?q=KSG&platform=common-gen4').status_code,400)
        self.assertEqual(self.client.get('/api/club/66712/info').status_code,401)
    def test_nx_recent_matches_keeps_platform_and_cache_separate(self):
        seen=[]
        class API:
            def __init__(self,platform='common-gen5'):self.platform=platform
            def get_club_matches(self,cid,**kw):
                seen.append(self.platform)
                return [{'matchId':kw['match_type'],'timestamp':1}]
        with patch.object(bridge,'FC27API',API):
            for platform in ['common-gen5','nx']:
                r=self.get('/api/club/66712/matches?platform='+platform)
                self.assertEqual(r.status_code,200);self.assertEqual(r.json['platform'],platform)
        self.assertEqual(seen.count('common-gen5'),3);self.assertEqual(seen.count('nx'),3)
    def test_absence_and_wrong_identity(self):
        with patch.object(club_search,'FC27API') as api:
            api.return_value.get_json.return_value={}
            self.assertEqual(self.get('/api/club/55/info').json['clubs'],[])
            api.return_value.get_json.return_value={'66':{'clubId':'99','name':'Wrong'}}
            self.assertEqual(self.get('/api/club/66/info').status_code,502)
if __name__=='__main__':unittest.main()
