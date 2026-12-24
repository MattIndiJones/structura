"""Offline checks of isolation, privacy, bilateral contracts and real bookings."""
from copy import deepcopy
from datetime import date, timedelta
import json
from types import SimpleNamespace
import pytest


def test_registration_uses_the_actor_tab_session_not_a_shared_old_identity(tmp_path, monkeypatch):
    from backend.app.services.agent_workshop.tools import Tools
    state = Store(tmp_path / "campaigns").create(CampaignConfig(months=1), 1)
    state["actors"]["hector"].update(url="http://127.0.0.1:9999",registered=True)
    directory = tmp_path / "instances" / "hector"
    directory.mkdir(parents=True)
    (directory / "agent_credentials.json").write_text(json.dumps({"username":"agent_hector","password":"fixture-password","email":"hector@recette.invalid"}))
    class Page:
        def goto(self,*args): pass
        def locator(self,*args): return self
        def fill(self,*args): pass
        def get_by_role(self,*args,**kwargs): return self
        def click(self): pass
        def expect_event(self, *args): return self
        def expect_response(self, *args): return self
        def __enter__(self): return self
        def __exit__(self, *args): pass
        @property
        def value(self): return SimpleNamespace(status=200)
        def wait_for_function(self,*args): pass
        def evaluate(self, expression):
            return "actor-tab-token" if "sessionStorage" in expression else "stale-other-actor-token"
    tools = Tools(tmp_path,state,None)
    monkeypatch.setattr(tools,"page",lambda key:Page())
    monkeypatch.setattr(tools,"refresh_native_facts",lambda key:None)
    monkeypatch.setattr(tools,"screenshot",lambda key:"fixture.png")
    def authenticated(key,method,path,body=None):
        assert tools.tokens[key] == "actor-tab-token"
        return {"id":4,"role":"user","username":"agent_hector","entity_id":2}
    monkeypatch.setattr(tools,"api",authenticated)
    try:
        assert tools.register("hector")["username"] == "agent_hector"
    finally:
        tools.close()
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select
from backend.app.api import trading, pricing
from backend.app.api import deals as deals_api
from backend.app.core.workflow import FixingStatus, DataCategory
from backend.app.api.auth import get_current_user
from backend.app.db.database import get_session
from backend.app.db.models import Entity, User, Counterparty, Deal
from backend.app.services.agent_workshop.store import Store, CampaignConfig
from backend.app.services.agent_workshop.engine import observation, check_books, Manager
from backend.app.services.agent_workshop.brain import action_schema
from backend.app.services.agent_workshop.lease import CampaignLease
from backend.app.services.scenario_market import create_market, history
from backend.app.runtime import business_today, data_path
from backend.tests.deals_patch import patch_deals


@pytest.fixture
def client():
    from sqlalchemy import event
    from backend.app.api import auth
    from backend.app.db.product_migrations import migrate_product_links
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    @event.listens_for(engine, "connect")
    def integrity(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        migrate_product_links(session.connection())
        session.add_all([Entity(id=1,name='Banque'), Entity(id=2,name='Autre')])
        session.flush()
        roles = [('front', 'user', 1), ('admin', 'organization_admin', 1),
                 ('ops', 'ops_maker', 1), ('foreign', 'user', 2)]
        headers = {}
        for uid, (name, role, entity) in enumerate(roles, start=1):
            user=User(id=uid,username=name,email=name+'@example.test',password_hash='test-only',entity_id=entity,role=role)
            session.add(user)
            headers[name]={'Authorization': 'Bearer '+auth._make_token(uid,role,entity,auth_version=user.auth_version)}
        session.add(Counterparty(id=1,name='Client',active=True))
        session.commit()
    app=FastAPI()
    for router in (auth.router, trading.router, pricing.router):
        app.include_router(router)
    def sessions():
        with Session(engine) as session:
            yield session
    app.dependency_overrides[get_session]=sessions
    try:
        with TestClient(app, headers=headers['front']) as browser:
            yield browser,headers,engine
    finally:
        engine.dispose()


def relationship(c,headers,**over):
    data={'counterparty_id':1,'reference':'REL-COMMON','status':'ACTIVE','effective_date':date.today().isoformat(),
        'note_distribution_allowed':True,'documentation_reference':'Programme fictif','gross_notional_limit':10000000}
    data.update(over)
    response=c.post('/api/trading/relationships',json=data,headers=headers['admin'])
    assert response.status_code==201,response.text
    return response.json()


def priced_booking(c, relation, side='SELL',issuer='Banque',reference='TRADE-0001',coupon=.08):
    start=date.today();maturity=start+timedelta(days=183);payment=maturity+timedelta(days=4)
    script='UNDERLYING AAA\nPARAM COUPON\nCONSTAT StartDate\nCONSTAT MaturityDate\nAT StartDate:\n  AAA.spot0 = AAA.spot@StartDate\nAT MaturityDate:\n  PAY 1 "Capital"\n  PAY COUPON "Coupon"'
    payload={'script':script,'underlyings':[{'name':'AAA','ticker':'AAA','ccy':'EUR','spot0':100,'sigma':.2,'q':.02}],
        'corr_matrix':[[1]],'r':.025,'T':183/365.25,'N':1000,'user_params':{'COUPON':coupon},
        'strike_date':str(start),'value_date':str(start),'maturity_date':str(maturity),'payment_date':str(payment),'settlement_ccy':'EUR',
        'constats':{'STARTDATE':{'date':str(start)},'MATURITYDATE':str(maturity)}}
    priced=c.post('/api/price',json=payload);assert priced.status_code==200,priced.text
    result=priced.json()
    return {'trade_reference':reference,'relationship_id':relation['id'],'issuer':issuer,'our_side':side,'instrument_reference':'NOTE-COMMON',
        'deal':{'sens':'achat' if side=='SELL' else 'vente','contrepartie':'Client','counterparty_id':1,'devise':'EUR','nominal':1000000,
        'product_type':'Coupon note','fair_value':result['price']*100,'price_traded':105,'trade_date':str(start),
        **{k:payload[k] for k in ['strike_date','value_date','maturity_date','payment_date','T']},
        'underlyings':[{'name':'AAA','ticker':'AAA','ccy':'EUR','s0_abs':100}], 'script_snapshot':script,
        'observation_times':[], 'market_snapshot':{},'pricing_receipt':result['pricing_receipt'],'transaction_format':'EMTN','instrument_family':'NOTE','documentation_reference':'Programme fictif'}}


def test_real_pricing_booking_idempotence_and_contract_identity(client):
    c,headers,engine=client;r=relationship(c,headers);payload=priced_booking(c,r)
    a=c.post('/api/trading/book-note',json=payload);assert a.status_code==201,a.text
    b=c.post('/api/trading/book-note',json=payload);assert b.status_code==201,b.text
    assert a.json()['deal_id']==b.json()['deal_id']
    changed=deepcopy(payload);changed['deal']['price_traded']=104
    assert c.post('/api/trading/book-note',json=changed).status_code==409
    with Session(engine) as s: assert len(s.exec(select(Deal)).all())==1
    changed=priced_booking(c,r,reference='TRADE-0002',coupon=.09)
    assert c.post('/api/trading/book-note',json=changed).status_code==409
    proof=c.post(f"/api/trading/executions/{a.json()['id']}/settle",json={'reference':'DVP-TEST'},headers=headers['ops'])
    assert proof.status_code==200 and proof.json()['settlement_status']=='SETTLED'


def test_incomplete_contract_and_external_resale_are_refused(client):
    c,headers,_=client;r=relationship(c,headers,status='PENDING',documentation_reference='')
    response=c.post('/api/trading/book-note',json=priced_booking(c,r));assert response.status_code==422
    edited={k:v for k,v in r.items() if k not in {'id','version'}}
    edited.update(status='ACTIVE',documentation_reference='Programme fictif',expected_version=1)
    assert c.put('/api/trading/relationships/'+str(r['id']),json=edited,headers=headers['admin']).status_code==200
    response=c.post('/api/trading/book-note',json=priced_booking(c,r,issuer='Banque externe'))
    assert response.status_code==422 and 'insuffisante' in response.text


def test_scope_version_and_otc_without_master(client):
    c,headers,_=client;r=relationship(c,headers)
    assert c.get('/api/trading/relationships',headers=headers['foreign']).json()==[]
    data={k:v for k,v in r.items() if k not in {'id','version'}};data['expected_version']=2
    assert c.put('/api/trading/relationships/'+str(r['id']),json=data,headers=headers['admin']).status_code==409
    data.pop('expected_version');data.update(reference='REL-OTC',otc_allowed=True,csa_required=True)
    assert c.post('/api/trading/relationships',json=data,headers=headers['admin']).status_code==422


def test_store_and_private_agent_observations(tmp_path):
    store=Store(tmp_path);state=store.create(CampaignConfig(months=1),1)
    state['messages']=[{'id':'secret','from':'bnp','to':'hector','case_id':'','body':'Private bank reply'},
        {'id':'public','from':'hector','to':'client','case_id':'','body':'Client offer'}]
    obs=observation(state,'sg',SimpleNamespace(tokens={}))
    assert obs['messages']==[] and obs['quotes']==[]
    assert store.list(2)==[]
    with pytest.raises(ValueError):store.path('../not-a-campaign')


def test_synthetic_history_cannot_look_ahead(tmp_path,monkeypatch):
    path=tmp_path/'scenario.json';create_market(path,'2025-10-08',42,12)
    result=history(['AIR.PA'],'2025-10-01','2025-10-08',path=path,as_of=date(2025,10,8))
    assert result['provider']=='SYNTHETIC_SCENARIO' and result['dates'][-1]=='2025-10-08'
    assert 'error' in history(['AIR.PA'],'2025-10-01','2025-10-09',path=path,as_of=date(2025,10,8))
    clock=tmp_path/'clock.json';clock.write_text(json.dumps({'now':'2025-10-08T09:00:00'}))
    monkeypatch.setenv('STRUCTURA_BUSINESS_CLOCK',str(clock));assert business_today()==date(2025,10,8)
    monkeypatch.setenv('STRUCTURA_DATA_DIR',str(tmp_path));assert data_path('structura.db')==tmp_path/'structura.db'


def test_note_rejects_otc_netting_and_changed_issuer_or_documentation(client):
    c,headers,_=client;r=relationship(c,headers)
    payload=priced_booking(c,r)
    payload['deal']['ccr_netting_set_id']=123
    assert c.post('/api/trading/book-note',json=payload).status_code==422
    payload['deal']['ccr_netting_set_id']=None
    payload['deal']['documentation_reference']='Other agreement'
    assert c.post('/api/trading/book-note',json=payload).status_code==422
    payload['deal']['documentation_reference']='Programme fictif'
    assert c.post('/api/trading/book-note',json=payload).status_code==201
    changed=priced_booking(c,r,reference='TRADE-0002',issuer='Other issuer',side='BUY')
    assert c.post('/api/trading/book-note',json=changed).status_code==409


def test_client_book_is_required_and_price_mismatch_is_detected():
    fields=dict(case_id='CASE-001',trade_reference='BANK',instrument_reference='NOTE',issuer='BNP',nominal=10e6,
        currency='EUR',price_traded=100,value_date='2025-10-08',contract_hash='terms')
    state={'cases':{'CASE-001':{'id':'CASE-001'}},'actors':{
        'hector':{'entity':'Hector','deals':[dict(fields,leg='HECTOR_BUY',our_side='BUY',counterparty='BNP'),dict(fields,trade_reference='CLIENT',price_traded=101,leg='HECTOR_SELL',our_side='SELL',counterparty='Client')]},
        'bnp':{'role':'bank','entity':'BNP','deals':[dict(fields,leg='BANK_SELL',our_side='SELL',counterparty='Hector')]},'client':{'entity':'Client','deals':[]}}}
    assert check_books(state)[0]['status']=='MATCHED'
    state['actors']['client']['deals'].append(dict(fields,trade_reference='CLIENT',price_traded=101,leg='CLIENT_BUY',our_side='BUY',counterparty='Hector'))
    assert check_books(state)[0]['status']=='COMPLETE'
    state['actors']['client']['deals'][0]['price_traded']=99
    assert check_books(state)[0]['status']=='MISMATCH'
    assert check_books(state)[0]['client_volume']==0


def test_lease_and_published_snapshot_are_independent(tmp_path,monkeypatch):
    lease=CampaignLease(tmp_path)
    with pytest.raises(ValueError): CampaignLease(tmp_path)
    lease.close()
    second=CampaignLease(tmp_path);second.close()
    from backend.app.services.agent_workshop import engine as engine_module
    local_store=Store(tmp_path/'campaigns')
    monkeypatch.setattr(engine_module,'store',local_store)
    state=local_store.create(CampaignConfig(months=1),1)
    manager=Manager();manager.key=state['id'];manager.published=deepcopy(state);manager.live=state
    state['actors']['hector']['status']='Unpublished mutation'
    snap=manager.snapshot(state['id'])
    assert snap['actors']['hector']['status']=='À préparer'
    snap['actors']['hector']['status']='Consumer mutation'
    assert manager.published['actors']['hector']['status']=='À préparer'


def test_official_user_fixing_survives_missing_provider(monkeypatch):
    deal = SimpleNamespace(maturity_date="2027-04-08")
    event=SimpleNamespace(id=34,event_date="2026-04-08",current_fixing_version_id=12,fixing_status=FixingStatus.VALIDATED.value,
        spots_json='{"AAA":100}',data_category=DataCategory.FIXING_OFFICIAL.value)
    version=SimpleNamespace(id=12,status=FixingStatus.VALIDATED.value,capture_actor_type='USER')
    audit=[]
    session=SimpleNamespace(get=lambda model,key:version,add=audit.append)
    patch_deals(monkeypatch, "_auto_yahoo_event_values", lambda *args:({}, {}, [{'code':'MISSING'}],False))
    patch_deals(monkeypatch, "_auto_yahoo_exception", lambda *args,**kw:pytest.fail('An official fixing must not reopen'))
    assert deals_api._auto_validate_yahoo_event(deal,event,[],{},session,1)==(False,None)
    assert event.fixing_status==FixingStatus.VALIDATED.value
    assert event.current_fixing_version_id==12 and version.status==FixingStatus.VALIDATED.value
    assert len(audit)==1 and audit[0].action=='OFFICIAL_FIXING_SOURCE_UNAVAILABLE'


def test_manual_maturity_uses_contract_date_not_rounded_time(monkeypatch):
    from backend.app.db.models import DealEvent
    event=DealEvent(id=1,deal_id=1,event_date='2026-04-08',t_years=.4983,fixing_status=FixingStatus.VALIDATED.value,data_category=DataCategory.FIXING_OFFICIAL.value)
    patch_deals(monkeypatch, "business_today", lambda:date(2026,4,8))
    patch_deals(monkeypatch, "_get_events", lambda *args:[event])
    patch_deals(monkeypatch, "replay_official_fixings", lambda *args:({'outcome':'final'},[]))
    result,failures=deals_api._user_exception_lifecycle_evaluation(SimpleNamespace(id=1,T=182/365.25,maturity_date='2026-04-08'),None)
    assert result['outcome']=='final' and not failures


def test_pending_booking_choices_do_not_repeat_the_completed_buy(tmp_path):
    state=Store(tmp_path).create(CampaignConfig(months=1,native_rfq=False),1)
    state['cases']['CASE-001']={'id':'CASE-001','month':0,'rfq_sent':True,'declines':[]}
    state['quotes']=[{'id':'q1','bank':'bnp','case_id':'CASE-001'}]
    state['accepted']['CASE-001']='q1';state['client_offers']['CASE-001']={'quote_id':'q1'};state['client_acceptances']=['CASE-001']
    state['actors']['hector']['deals']=[dict(id=1,case_id='CASE-001',leg='HECTOR_BUY',issuer='BNP',our_side='BUY',nominal=1e6,price_traded=100,settlement_status='SETTLED')]
    state['actors']['hector']['history']=[{'tool':'mail','status':'SUCCESS','result':{}},{'tool':'wait','status':'SUCCESS','result':{}}]
    obs=observation(state,'hector',SimpleNamespace(tokens={'hector':'private'}))
    assert obs['book_tasks']=={'CASE-001':['HECTOR_SELL']}
    assert obs['cases'][0]['client_accepted'] is True and obs['cases'][0]['accepted_quote_id']=='q1'
    assert 'wait' not in obs['available_tools'] and 'mail' not in obs['available_tools']
    schema=action_schema(state['actors']['hector'],obs)
    branch=next(b for b in schema['anyOf'] if b['properties']['tool']['const']=='book')
    assert branch['properties']['args']['properties']['leg']['enum']==['HECTOR_SELL']


def test_control_from_another_controller_is_acknowledged(tmp_path,monkeypatch):
    from backend.app.services.agent_workshop import engine as engine_module
    local_store=Store(tmp_path);state=local_store.create(CampaignConfig(months=1),1)
    state['status']='RUNNING';local_store.save(state)
    monkeypatch.setattr(engine_module,'store',local_store)
    reader=Manager();reader.control(state['id'],'pause')
    assert reader.snapshot(state['id'])['status']=='PAUSING'
    runner=Manager();runner.key=state['id'];runner.live=state
    assert runner.consume_command() is False and runner.pause.is_set()
    reader.control(state['id'],'resume');runner.consume_command()
    assert not runner.pause.is_set()
    reader.control(state['id'],'stop');assert runner.consume_command() is True


def test_contract_draw_and_current_quote_choices(tmp_path):
    from backend.app.services.agent_workshop.store import contract_mandate
    state=Store(tmp_path).create(CampaignConfig(contract_scenario='random',seed=17),1)
    assert contract_mandate(state)==contract_mandate(deepcopy(state))
    state['config']['contract_scenario']='all_complete'
    assert all(v['note_ready'] and v['otc_ready'] for k,v in contract_mandate(state).items() if k!='client')
    observation_data={'connected':True,'available_tools':['offer'],'cases':[
        {'id':'CASE-001','client_accepted':True},{'id':'CASE-002','client_accepted':False}],
        'quotes':[{'id':'old','case_id':'CASE-001'},{'id':'new-cheap','case_id':'CASE-002'},{'id':'new-expensive','case_id':'CASE-002'}]}
    schema=action_schema(state['actors']['hector'],observation_data)
    assert schema['anyOf'][0]['properties']['args']['properties']['quote_id']['enum']==['new-cheap','new-expensive']


def test_normal_instance_keeps_its_local_calendar_day(monkeypatch):
    from backend.app import runtime
    class LocalDate(date):
        @classmethod
        def today(cls):return cls(2026,10,9)
    monkeypatch.delenv('STRUCTURA_BUSINESS_CLOCK',raising=False)
    monkeypatch.setattr(runtime,'date',LocalDate)
    assert runtime.business_today()==date(2026,10,9)


def test_all_documentation_refusals_close_the_need_without_a_fake_trade(tmp_path,monkeypatch):
    from backend.app.services.agent_workshop.tools import Tools
    state=Store(tmp_path).create(CampaignConfig(include_sg=False,environment='legacy'),1)
    state['cases']['CASE-001']={'id':'CASE-001','declines':[]}
    tools=Tools(tmp_path,state,None)
    def refuse(*args):raise ValueError('EXPECTED_REFUSAL : missing contracts')
    monkeypatch.setattr(tools,'eligible',refuse)
    try:
        for bank in ('bnp','ca'):
            state['messages'].append({'to':bank,'case_id':'CASE-001'})
            with pytest.raises(ValueError,match='EXPECTED_REFUSAL'):tools.quote(bank,'CASE-001')
        assert state['cases']['CASE-001']['outcome']=='NO_QUOTE'
        assert check_books(state)[0]['status']=='NO_TRADE'
        assert not state['quotes'] and not any(a['deals'] for a in state['actors'].values())
        result=tools.execute('achille','report',{'kind':'USAGE','description':'Proposition commerciale à corriger'})
        assert result['source']=='AGENT'
        with pytest.raises(ValueError,match='register'):tools.execute('achille','api',{'path':'/api/deals'})
    finally:tools.close()


def test_atomic_save_retries_a_brief_windows_reader_lock(tmp_path,monkeypatch):
    from pathlib import Path
    from backend.app.services.agent_workshop.persistence import atomic_write
    real_replace=Path.replace;attempts=[]
    def locked_then_available(self,target):
        attempts.append(target)
        if len(attempts)<3:raise PermissionError('Transient Windows read lock')
        return real_replace(self,target)
    monkeypatch.setattr(Path,'replace',locked_then_available)
    target=tmp_path/'state.json';target.write_text('old')
    atomic_write(target,'new')
    assert target.read_text()=='new' and len(attempts)==3
    assert not list(tmp_path.glob('*.next'))


def test_risk_choices_exclude_a_counterparty_already_reviewed_today(tmp_path):
    state=Store(tmp_path).create(CampaignConfig(months=1),1)
    state['config']['exploratory_actions']=True
    actor=state['actors']['hector']
    actor['otc_sets']={'bnp':1,'sg':2}
    actor['risk_runs']=[{'date':state['business_date'],'party':'bnp'}]
    state['cases']['CASE-001']={'id':'CASE-001','month':0,'rfq_sent':False,'declines':[]}
    obs=observation(state,'hector',SimpleNamespace(tokens={'hector':'private'}))
    assert obs['risk_parties']==['sg']
    schema=action_schema(actor,obs)
    risk=next(b for b in schema['anyOf'] if b['properties']['tool']['const']=='risk')
    assert risk['properties']['args']['properties']['party']['enum']==['sg']


@pytest.mark.parametrize('prefix',['/api/agent-workshop','/api/admin/agent-workshop'])
def test_actor_installation_cannot_inspect_or_control_parent_campaigns(monkeypatch,prefix):
    from backend.app.api import agent_workshop
    monkeypatch.setenv('STRUCTURA_WORKSHOP_CHILD','1')
    monkeypatch.setattr(agent_workshop.manager,'snapshot',lambda *a:pytest.fail('Parent state must remain inaccessible'))
    app=FastAPI();app.include_router(agent_workshop.router);app.include_router(agent_workshop.admin_router)
    app.dependency_overrides[get_current_user]=lambda:SimpleNamespace(id=1,role='admin')
    with TestClient(app) as c:
        for path in ('','/models','/'+'a'*32,'/'+'a'*32+'/export'):
            assert c.get(prefix+path).status_code==403
        assert c.post(prefix+'/'+'a'*32+'/start').status_code==403
        assert c.post(prefix,json={}).status_code==403


def test_regular_user_cannot_run_or_read_agent_recipes(tmp_path,monkeypatch):
    from backend.app.api import agent_workshop
    local_store=Store(tmp_path)
    monkeypatch.delenv('STRUCTURA_WORKSHOP_CHILD',raising=False)
    monkeypatch.setattr(agent_workshop,'store',local_store)
    monkeypatch.setattr(agent_workshop.manager,'snapshot',local_store.load)
    app=FastAPI();app.include_router(agent_workshop.router);app.include_router(agent_workshop.admin_router)
    app.dependency_overrides[get_current_user]=lambda:SimpleNamespace(id=3,role='user')
    other=local_store.create(CampaignConfig(months=1),1)
    with TestClient(app) as c:
        created=c.post('/api/agent-workshop',json={'months':1})
        assert created.status_code==403
        assert c.get('/api/agent-workshop/'+other['id']).status_code==403
        assert c.get('/api/agent-workshop').status_code==403
        assert c.get('/api/admin/agent-workshop').status_code==403


def test_native_request_is_visible_before_response_and_refusals_are_retained(tmp_path,monkeypatch):
    import httpx
    from backend.app.services.agent_workshop import engine as controller
    from backend.app.services.agent_workshop.brain import Decision
    from backend.app.services.agent_workshop.tools import Tools
    local_store=Store(tmp_path);state=local_store.create(CampaignConfig(),1)
    monkeypatch.setattr(controller,'store',local_store)
    runner=Manager();runner.key=state['id'];runner.live=state
    decision=Decision(tool='api',args={'path':'/api/trading/book-note','password':'secret'},reason='Booker dans mon installation')
    runner.begin_activity('hector','THINKING',tasks=['Booker la vente au client'])
    thinking=runner.snapshot(state['id'])
    runner.begin_activity('hector','EXECUTING',decision)
    assert thinking['activity']['phase']=='THINKING'
    assert thinking['activity']['tool'] is None
    assert runner.snapshot(state['id'])['activity']['args']['password']=='[REDACTED]'
    state['actors']['hector']['url']='http://private.invalid'
    tools=Tools(tmp_path,state,None,on_activity=runner.request_activity)
    tools.http.close()
    def reject(request):
        pending=runner.snapshot(state['id'])['activity']
        assert pending['request']=={'method':'POST','path':'/api/trading/book-note','status':'PENDING'}
        assert pending['http_calls']==[]
        assert state['actions']==[]
        return httpx.Response(422,json={'detail':'Documentation absente'})
    tools.http=httpx.Client(transport=httpx.MockTransport(reject))
    try:
        with pytest.raises(ValueError,match='Documentation absente'):
            tools.api('hector','POST','/api/trading/book-note',{})
        finished=runner.snapshot(state['id'])['activity']
        assert finished['request']['status']==422
        assert finished['http_calls']==[{'method':'POST','path':'/api/trading/book-note','status':422}]
        runner.request_activity('bnp',{'path':'/api/price'},[])
        assert runner.snapshot(state['id'])['activity']==finished
    finally:tools.close()


def test_controller_publishes_decision_execution_and_clears_activity_on_stop(tmp_path,monkeypatch):
    import httpx
    import playwright.sync_api
    from backend.app.services.agent_workshop import engine as controller
    from backend.app.services.agent_workshop.brain import Decision
    from backend.app.services.agent_workshop.tools import Tools
    local_store=Store(tmp_path);state=local_store.create(CampaignConfig(coaching=False),1)
    monkeypatch.setattr(controller,'store',local_store)
    runner=Manager();runner.key=state['id'];runner.live=state
    observed=[]
    class PrivateInstances:
        def __init__(self,*args):pass
        def start(self):state['actors']['hector']['url']='http://private.invalid'
        def stop(self):
            assert runner.snapshot(state['id'])['status']=='STOPPING'
            observed.append('closed')
        def provision_owner(self,*args):pass
    class Browser:
        def close(self):pass
    class Playwright:
        def __enter__(self):return SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kw:Browser()))
        def __exit__(self,*args):pass
    class NativeTools(Tools):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs);self.http.close()
            self.http=httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,json={'deals':[]})))
        def execute(self,key,tool,args):
            observed.append(runner.snapshot(state['id'])['activity']['phase'])
            result=self.api(key,'GET','/api/deals')
            runner.cancel.set()
            return result
    def decide(*args):
        observed.append(runner.snapshot(state['id'])['activity']['phase'])
        return Decision(tool='api',args={'path':'/api/deals'},reason='Lire mon book'),{'seconds':.01}
    monkeypatch.setattr(controller,'Instances',PrivateInstances)
    monkeypatch.setattr(controller,'Tools',NativeTools)
    monkeypatch.setattr(controller,'observation',lambda *args:{'messages':[],'possible_actions':['Lire mon book'],'connected':True,'relation_tasks':[],'available_tools':['api'],'solicitations':['read-book']})
    monkeypatch.setattr(controller,'decide',decide)
    monkeypatch.setattr(controller,'prepare_model',lambda config, *args:{'model':config['model'],'seconds':0})
    monkeypatch.setattr(playwright.sync_api,'sync_playwright',lambda:Playwright())
    runner.run()
    final=runner.snapshot(state['id'])
    assert observed==['THINKING','EXECUTING','closed']
    assert final['status']=='STOPPED' and final['activity'] is None and final['active_actor'] is None
    assert final['actions'][0]['http_calls']==[{'method':'GET','path':'/api/deals','status':200}]
    assert final['actions'][0]['started_at'] and final['actions'][0]['completed_at']
    assert final['actions'][0]['duration_seconds']>=0


def test_resolved_error_advice_does_not_block_current_work(tmp_path):
    state=Store(tmp_path).create(CampaignConfig(months=1),1)
    actor=state['actors']['hector']
    actor['memory']=['Ancien délai dépassé : attendre le superviseur.']
    actor['coaching_notes']=[
        {'type':'ERROR','tool':'model','text':actor['memory'][0]},
        {'type':'COMMERCIAL','tool':'propose','text':'Le capital n’est pas garanti.'}]
    actor['history']=[{'tool':'register','status':'SUCCESS','result':{'username':'hector'}}]
    obs=observation(state,'hector',SimpleNamespace(tokens={'hector':'private'}))
    assert obs['memory']==['Le capital n’est pas garanti.']
    assert 'relationship' in obs['available_tools']
    actor['history'].append({'tool':'book','status':'FAILED','result':{'error':'PRICING_RECEIPT expiré'}})
    actor['coaching_notes'].append({'type':'ERROR','tool':'book','text':'Reprice avant de retenter.'})
    obs=observation(state,'hector',SimpleNamespace(tokens={'hector':'private'}))
    assert 'Reprice avant de retenter.' in obs['memory']
    assert 'reprice' in obs['available_tools']


def test_reports_and_confirmations_do_not_bypass_the_conversation_bound(tmp_path):
    state=Store(tmp_path).create(CampaignConfig(months=1),1)
    actor=state['actors']['hector']
    actor['history']=[{'tool':tool,'status':'SUCCESS','result':{}} for tool in ('report','mail')]
    obs=observation(state,'hector',SimpleNamespace(tokens={'hector':'private'}))
    assert set(obs['available_tools'])=={'relationship','crm'}
    actor['history'][-1]['status']='FAILED'
    obs=observation(state,'hector',SimpleNamespace(tokens={'hector':'private'}))
    assert {'report','help','browser'} <= set(obs['available_tools'])


def test_free_api_uses_routes_discovered_in_current_native_openapi(tmp_path):
    import re
    import httpx
    from backend.app.services.agent_workshop.tools import Tools
    state=Store(tmp_path).create(CampaignConfig(months=1),1)
    state['actors']['client']['url']='http://private.invalid'
    tools=Tools(tmp_path,state,None)
    tools.tokens['client']='private'
    assert 'api' not in observation(state,'client',tools)['available_tools']
    tools.http.close()
    tools.http=httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,json={
        'paths':{'/api/deals/{deal_id}':{'get':{'summary':'Consulter le deal'}}}})))
    try:
        tools.help('client','deals',remember=False)
        assert 'api' not in observation(state,'client',tools)['available_tools']
        found=tools.help('client','deals')
        assert found['operations']==state['actors']['client']['api_capabilities']
        obs=observation(state,'client',tools)
        assert 'api' in obs['available_tools']
        schema=action_schema(state['actors']['client'],obs)
        branch=next(b for b in schema['anyOf'] if b['properties']['tool']['const']=='api')
        args=branch['properties']['args']['anyOf'][0]['properties']
        assert args['method']=={'const':'GET'}
        pattern=args['path']['pattern']
        assert re.fullmatch(pattern,'/api/deals/12') and re.fullmatch(pattern,'/api/deals/12?view=detail')
        assert not re.fullmatch(pattern,'/api/ccr')
        assert not re.fullmatch(pattern,'/api/deals/12/events')
    finally:tools.close()


def test_business_progress_requires_changed_workflow_facts(tmp_path):
    from backend.app.services.agent_workshop.engine import workflow_facts
    state=Store(tmp_path).create(CampaignConfig(months=1),1)
    before=workflow_facts(state)
    state['incidents'].append({'description':'Ancien message'})
    state['messages'].append({'body':'Confirmation de réception'})
    state['actors']['hector']['history'].append({'tool':'mail','status':'SUCCESS'})
    assert workflow_facts(state)==before
    state['actors']['hector']['relations']['bnp']={'status':'ACTIVE'}
    assert workflow_facts(state)!=before


def test_model_context_keeps_terms_without_duplicate_pricing_or_native_receipts(tmp_path):
    state=Store(tmp_path).create(CampaignConfig(months=1),1)
    pricing={'script':'FULL_PAYOFF_SCRIPT','user_params':{'COUPON':.08,'M_KI_BAR':.6},'strike_date':'2025-10-13','maturity_date':'2026-04-13'}
    case={'id':'CASE-001','month':0,'rfq_sent':True,'declines':[],'pricing':pricing}
    state['cases'][case['id']]=case
    state['messages'].append({'id':'m1','from':'hector','to':'bnp','case_id':case['id'],'body':'Demande de prix','attachment':deepcopy(case)})
    state['actors']['bnp']['history'].append({'tool':'review','status':'SUCCESS','result':{'date':'2025-10-13','deals':2,'valuations':[{'receipt':'large'}],'fixings':[]}})
    obs=observation(state,'bnp',SimpleNamespace(tokens={'bnp':'private'}))
    assert obs['cases'][0]['terms']['coupon_percent']==8
    assert obs['cases'][0]['terms']['capital_barrier_percent']==60
    assert 'user_params' not in obs['cases'][0]['terms']
    assert 'pricing' not in obs['messages'][0]['attachment']
    assert obs['my_last_results'][0]['result']['valuations']==1
    assert state['messages'][0]['attachment']['pricing']==pricing


def test_context_percentages_do_not_change_frozen_pricing_units():
    from backend.app.services.agent_workshop.engine import context_terms
    case={'template':'phoenix','pricing':{'user_params':{'COUPON':.08,'M_KI_BAR':.6,'M_AC_BAR':1.,'M_CPN_BAR':.7}}}
    original=deepcopy(case)
    terms=context_terms(case)
    assert (terms['coupon_percent'],terms['capital_barrier_percent'],terms['autocall_barrier_percent'],terms['coupon_barrier_percent'])==(8,60,100,70)
    assert terms['coupon_conditional'] is True
    assert case==original
    state=Store().initial_state(CampaignConfig(),1)
    schema=action_schema(state['actors']['client'],{'connected':True,'available_tools':['request']})
    coupon=schema['anyOf'][0]['properties']['args']['properties']['coupon']
    assert 'pourcentage' in coupon['description'] and coupon['maximum']==30


def test_large_native_api_result_is_bounded_without_losing_saved_evidence():
    from backend.app.services.agent_workshop.engine import context_result
    rows=[{'id':i,'script_snapshot':'Full original contract '*200} for i in range(20)]
    action={'tool':'api','status':'SUCCESS','result':rows}
    result=context_result(action)
    assert result['complete_evidence_saved'] is True and len(result['preview'])==2600
    assert action['result']==rows and len(action['result'])==20


def test_bank_sees_own_decline_without_competitors_responses(tmp_path):
    state=Store(tmp_path).create(CampaignConfig(),1)
    state['cases']['CASE-001']={'id':'CASE-001','month':0,'rfq_sent':True,'declines':['ca','sg'], 'rfq_id':123,'opportunity_id':45}
    state['messages'].append({'id':'rfq','from':'hector','to':'ca','case_id':'CASE-001','body':'Demande de prix'})
    obs=observation(state,'ca',SimpleNamespace(tokens={'ca':'private'}))
    assert obs['cases'][0]['my_declined'] is True
    assert 'declines' not in obs['cases'][0] and 'rfq_id' not in obs['cases'][0]
    assert 'opportunity_id' not in obs['cases'][0]


def test_quiet_actor_waits_until_a_real_message_or_task_arrives(tmp_path):
    state=Store(tmp_path).create(CampaignConfig(),1)
    actor=state['actors']['ca']
    actor['relations']['hector']={'status':'PENDING','otc_allowed':False}
    actor['history']=[{'tool':tool,'status':'SUCCESS','result':{},'business_progress':False} for tool in ('mail','mail')]
    tools=SimpleNamespace(tokens={'ca':'private'})
    assert observation(state,'ca',tools)['available_tools']==['wait']
    state['messages'].append({'id':'new','from':'hector','to':'ca','case_id':'','body':'Question sur votre documentation'})
    assert 'mail' in observation(state,'ca',tools)['available_tools']
    actor['seen_message_ids']=['new']
    state['cases']['CASE-001']={'id':'CASE-001','month':0,'rfq_sent':True,'declines':[]}
    state['messages'].append({'id':'rfq','from':'hector','to':'ca','case_id':'CASE-001','body':'Coter ou décliner'})
    assert {'quote','decline'} <= set(observation(state,'ca',tools)['available_tools'])


def test_context_focus_preserves_previous_terms_and_unfinished_bookings(tmp_path):
    state=Store(tmp_path).create(CampaignConfig(native_rfq=False),1)
    state['month']=1
    old={'id':'CASE-001','month':0,'rfq_sent':True,'declines':[], 'pricing':{'user_params':{'COUPON':.08}}}
    state['cases'][old['id']]=old
    tools=SimpleNamespace(tokens={'client':'private'})
    assert observation(state,'client',tools)['cases'][0]['terms']['coupon_percent']==8
    current={'id':'CASE-002','month':1,'rfq_sent':False,'declines':[], 'pricing':{'user_params':{'COUPON':.09}}}
    state['cases'][current['id']]=current
    obs=observation(state,'client',tools)
    assert [c['id'] for c in obs['cases']]==['CASE-002']
    assert obs['historical_cases_count']==1 and len(state['cases'])==2
    state['accepted']['CASE-001']='old-quote'
    state['client_acceptances']=['CASE-001']
    state['client_offers']['CASE-001']={'quote_id':'old-quote'}
    obs=observation(state,'client',tools)
    assert obs['book_tasks']=={'CASE-001':['CLIENT_BUY']}
    assert [c['id'] for c in obs['cases']]==['CASE-001','CASE-002']


def test_snapshot_distinguishes_a_stale_running_record_from_an_external_controller(tmp_path,monkeypatch):
    from backend.app.services.agent_workshop import engine as controller
    local_store=Store(tmp_path);state=local_store.create(CampaignConfig(),1)
    state['status']='RUNNING';local_store.save(state)
    monkeypatch.setattr(controller,'store',local_store)
    reader=Manager()
    assert reader.snapshot(state['id'])['controller_active'] is False
    assert not (local_store.path(state['id'])/'run.lock').exists()
    lease=CampaignLease(local_store.path(state['id']))
    try:
        assert reader.snapshot(state['id'])['controller_active'] is True
    finally:lease.close()
    assert reader.snapshot(state['id'])['controller_active'] is False


def test_campaign_listing_uses_current_snapshot_without_exposing_other_owners(tmp_path,monkeypatch):
    from backend.app.api import agent_workshop
    local_store=Store(tmp_path)
    mine=local_store.create(CampaignConfig(),3);mine.update(status='RUNNING',turns=0);local_store.save(mine)
    local_store.create(CampaignConfig(),1)
    monkeypatch.setattr(agent_workshop,'store',local_store)
    calls=[]
    def snapshot(key):
        calls.append(key)
        return {**mine,'status':'COMPLETED','turns':47,'controller_active':False}
    monkeypatch.setattr(agent_workshop.manager,'snapshot',snapshot)
    rows=agent_workshop.listing(SimpleNamespace(id=3))
    assert calls==[mine['id']] and len(rows)==1
    assert rows[0]['status']=='COMPLETED' and rows[0]['turns']==47
