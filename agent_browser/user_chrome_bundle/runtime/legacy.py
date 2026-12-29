"""Native v3 adapter for the public TMWebDriver methods used by GenericAgent."""
import importlib.util
import json
from pathlib import Path
import uuid

class NativeDriver:
    def __init__(self):
        spec=importlib.util.spec_from_file_location('agent_browser_native_bridge',Path(__file__).with_name('bridge.py'))
        self.bridge=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.bridge)
        self.session_id='genericagent-'+str(uuid.uuid4())
        self.default_session_id=None
        self.latest_session_id=None
        self.is_remote=False

    def get_all_sessions(self):
        sessions=[]
        for profile in self.bridge.rpc('profiles')['profiles']:
            if not profile['connected']:continue
            for tab in self.bridge.rpc('tabs',{'profileId':profile['id']})['tabs']:
                sessions.append({**tab,'tabId':tab['id'],'id':profile['id']+':'+str(tab['id']),
                    'profileId':profile['id'],'profileName':profile['name'],'type':'native'})
        return sessions

    def get_session_dict(self):return {s['id']:s['url'] for s in self.get_all_sessions()}

    def find_session(self,url_pattern):
        return [(s['id'],s) for s in self.get_all_sessions() if url_pattern in s['url']]

    def set_session(self,url_pattern):
        matches=self.find_session(url_pattern)
        if len(matches)!=1:raise ValueError('Expected exactly one matching tab; select its profileId:tabId explicitly.')
        self.default_session_id=matches[0][0];return self.default_session_id

    def execute_js(self,code,timeout=15,session_id=None):
        sid=str(session_id or self.default_session_id or '')
        tab=next((s for s in self.get_all_sessions() if s['id']==sid),None)
        if not tab:raise ValueError('Explicit live profileId:tabId required. Scan and select a tab; no fallback will be used.')
        args={'profileId':tab['profileId'],'sessionId':self.session_id,'tabId':tab['tabId'],'expectedUrl':tab['url']}
        if isinstance(code,str):
            try:parsed=json.loads(code);code=parsed if isinstance(parsed,dict) else code
            except ValueError:pass
        if isinstance(code,dict):
            cmd=code.get('cmd');method=code.get('method')
            if cmd=='tabs' and method in ('list',None):return {'data':self.bridge.rpc('tabs',args)['tabs']}
            if cmd=='tabs' and method=='create':return {'data':self.bridge.rpc('open',{k:v for k,v in {**args,'url':code['url']}.items() if k!='tabId'})}
            if cmd=='cookies':return {'data':self.bridge.rpc('cookies',{**args,'url':code.get('url',tab['url']),'includeValues':code.get('includeValues') is True})['items']}
            if cmd!='cdp':raise ValueError('Use v3 MCP tools for '+str(cmd)+'. Extension management/focus commands are not migrated.')
        self.bridge.rpc('open',{**args,'url':tab['url'],'allowActive':True})
        if isinstance(code,dict):result=self.bridge.rpc('cdp',{**args,'cdpMethod':code['method'],'params':code.get('params',{})},timeout=timeout)
        else:
            # Preserve both expression syntax and legacy top-level return/await scripts.
            expression='(async()=>{const c='+json.dumps(code)+';let fn;try{fn=new Function("return ("+c+"\\n)")}catch(e){if(!(e instanceof SyntaxError))throw e;fn=new (Object.getPrototypeOf(async function(){}).constructor)(c)}const r=await fn();if(r instanceof Element)return r.outerHTML;if(r instanceof NodeList||r instanceof HTMLCollection||r?.jquery)return Array.from(r).map(e=>e.outerHTML);return r})()'
            result=self.bridge.rpc('evaluate',{**args,'expression':expression,'timeoutMs':min(int(timeout*1000),30000)},timeout=max(timeout,2))
            result=result.get('value')
        return {'data':result}

    def jump(self,url,timeout=10):
        sid=self.default_session_id
        tab=next((s for s in self.get_all_sessions() if s['id']==sid),None)
        if not tab:raise ValueError('Select an explicit live session first.')
        args={'profileId':tab['profileId'],'sessionId':self.session_id,'tabId':tab['tabId'],'expectedUrl':tab['url']}
        self.bridge.rpc('open',{**args,'url':tab['url'],'allowActive':True})
        return self.bridge.rpc('navigate',{**args,'url':url},timeout=timeout)

    def release(self,close_created=None):
        """Return receipts in profile order, or raise with receipts keyed by profile ID."""
        receipts={}
        for profile in self.bridge.rpc('profiles')['profiles']:
            if profile['connected']:
                args={'profileId':profile['id'],'sessionId':self.session_id}
                if close_created is not None:args['closeCreated']=close_created
                receipts[profile['id']]=self.bridge.rpc('release',args)
        # A pending submission in one profile must not strand the next one.
        # Older extensions return counts without an explicit success flag.
        for result in receipts.values():
            if isinstance(result,dict) and result.get('code')=='RELEASE_PARTIAL':
                code='RELEASE_PARTIAL'
            elif (isinstance(result,dict) and result.get('ok',True) is True
                  and not result.get('failures') and not result.get('remainingIds')
                  and type(result.get('closed')) is int and type(result.get('released')) is int
                  and 0<=result['closed']<=result['released']):
                continue
            else:
                code='RELEASE_UNCONFIRMED'
            error=self.bridge.BridgeError(code,'Inspect the release receipts and current tabs before continuing.')
            error.receipts=receipts
            raise error
        self.default_session_id=None
        return list(receipts.values())
