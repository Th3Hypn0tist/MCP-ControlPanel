import curses
import curses.textpad
import time
import json
import subprocess
from pathlib import Path
import urllib.request

def run(core):
    curses.wrapper(lambda screen: main(screen,core))

def main(screen,core):
    registry=core.load_registry()
    sources=registry.setdefault('sources',{})
    services=registry['services']
    catalog_path=core.base_dir()/'catalog.json'
    tab=0
    selected=0
    message=''
    def prompt(label,default=''):
        screen.timeout(-1)
        value=str(default)
        cursor=len(value)
        try:
            while True:
                screen.erase()
                h,w=screen.getmaxyx()
                if h<5 or w<12:
                    screen.addnstr(0,0,'Resize terminal',max(1,w-1))
                    if screen.getch()==27: raise ValueError('Cancelled')
                    continue
                screen.addnstr(0,0,label,w-1)
                start=max(0,cursor-w+3)
                screen.addnstr(2,0,value[start:],w-1)
                screen.addnstr(4 if h>5 else 3,0,'Enter: accept  Esc: cancel',w-1)
                screen.move(2,cursor-start)
                screen.refresh()
                k=screen.get_wch()
                if k in ('\n','\r'): return value
                if k=='\x1b': raise ValueError('Cancelled')
                if k==curses.KEY_LEFT: cursor=max(0,cursor-1)
                elif k==curses.KEY_RIGHT: cursor=min(len(value),cursor+1)
                elif k==curses.KEY_HOME: cursor=0
                elif k==curses.KEY_END: cursor=len(value)
                elif k in (curses.KEY_BACKSPACE,'\x7f','\b'):
                    if cursor: value=value[:cursor-1]+value[cursor:];cursor-=1
                elif k==curses.KEY_DC: value=value[:cursor]+value[cursor+1:]
                elif isinstance(k,str) and k.isprintable():
                    value=value[:cursor]+k+value[cursor:];cursor+=1
        finally:
            screen.timeout(500)
    def show_logs(row):
        p=core.logs_dir()/f"{row['port']}.log"
        offset=0
        while True:
            screen.erase()
            h,w=screen.getmaxyx()
            if p.exists():
                with p.open('rb') as stream:
                    stream.seek(max(0,p.stat().st_size-262144))
                    lines=stream.read().decode(errors='replace').splitlines()
            else: lines=['No log yet']
            end=max(0,len(lines)-offset)
            for i,v in enumerate(lines[max(0,end-max(1,h-2)):end]):
                screen.addnstr(i,0,v.replace('\t','    '),max(1,w-1))
            if h>1: screen.addnstr(h-2,0,'Up/Down: scroll  Esc: back',max(1,w-1))
            screen.refresh()
            k=screen.getch()
            if k in (27,ord('q')): return
            if k==curses.KEY_UP: offset=min(len(lines),offset+1)
            if k==curses.KEY_DOWN: offset=max(0,offset-1)
    def update_source(source):
        if not source.get('checkout'): raise ValueError('Not a Git source')
        root=Path(source['checkout'])
        if core.git(root,'status','--porcelain'): raise ValueError('Local changes')
        core.git(root,'fetch')
        old=core.git(root,'rev-parse','HEAD')
        new=core.git(root,'rev-parse','@{upstream}')
        if old==new: return
        if prompt(f'Update {old[:8]} -> {new[:8]}? [y/N]').lower()!='y': return
        key=next(k for k,v in sources.items() if v is source)
        instances=[x for x in services if x.get('source')==key]
        running=[x for x in instances if core.owned_pid(x)]
        previous=source.copy()
        snapshots=[(x,x.copy()) for x in instances]
        old_manifest,_=core.manifest(root)
        try:
            for x in running: core.stop_service(x,registry)
            core.git(root,'merge','--ff-only',new)
            m,entry=core.manifest(root)
            if m['id']!=old_manifest['id'] or m.get('arguments',[])!=old_manifest.get('arguments',[]): raise ValueError('Manifest arguments changed')
            source.update(file=str(entry),version=m['version'],revision=new)
            for x in instances: x.update(file=str(entry),version=m['version'],revision=new)
            core.save_registry(registry)
            for x in running:
                core.start_service(x,registry)
                deadline=time.monotonic()+10
                while time.monotonic()<deadline and core.owned_pid(x) and not core.endpoint_alive(x['port']): time.sleep(.2)
                if not core.owned_pid(x) or not core.endpoint_alive(x['port']): raise RuntimeError('Startup failed')
        except Exception:
            for x in running:
                if core.owned_pid(x): core.stop_service(x,registry)
            core.git(root,'reset','--keep',old)
            source.clear();source.update(previous)
            for x,snapshot in snapshots:
                x.clear();x.update(snapshot,pid=None,starttime=None)
            core.save_registry(registry)
            for x in running: core.start_service(x,registry)
            raise
    def catalog():
        return json.loads(catalog_path.read_text())['sources']
    def install(url):
        import re
        match=re.fullmatch(r'https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?',url)
        if not match or any(x in ('.','..') for x in match.groups()):
            raise ValueError('Invalid GitHub URL')
        config=core.base_dir()/'config.json'
        if config.exists():
            root=Path(json.loads(config.read_text())['install_root'])
        else:
            root=Path(prompt('Installation directory',core.base_dir()/'MCP')).expanduser().resolve()
            config.write_text(json.dumps({'install_root':str(root)}))
        root.mkdir(parents=True,exist_ok=True)
        checkout=root/match.group(2)
        if checkout.exists(): raise ValueError('Checkout already exists')
        if prompt('Install trusted code? [y/N]').lower()!='y': return
        subprocess.run(['git','clone','--',url,str(checkout)],check=True,capture_output=True)
        m,entry=core.manifest(checkout)
        if m['id'] in sources: raise ValueError('Source already registered')
        sources[m['id']]={'id':m['id'],'name':m['name'],'file':str(entry),'checkout':str(checkout),'repository':url,'version':m['version'],'revision':core.git(checkout,'rev-parse','HEAD')}
        core.save_registry(registry)
    def configure(source,old=None):
        name=prompt('Instance name',old['name'] if old else source['name'])
        port=int(prompt('Port',old['port'] if old else core.suggest_port(registry)))
        if not 1024<=port<=65535 or any(x is not old and x['port']==port for x in services):
            raise ValueError('Invalid or duplicate port')
        if (not old or port!=old['port']) and core.endpoint_alive(port): raise ValueError('Port occupied')
        args=[]
        if source.get('checkout'):
            m,_=core.manifest(Path(source['checkout']))
            for i,arg in enumerate(m.get('arguments',[])):
                v=prompt(arg['name'],old['args'][i] if old and i<len(old['args']) else '')
                if arg.get('required') and not v: raise ValueError('Required argument')
                if arg.get('type')=='path' and v:
                    v=str(Path(v).expanduser().resolve())
                    if Path(v).is_relative_to(Path(source['checkout']).resolve()): raise ValueError('Data must be outside source')
                args.append(v)
        else:
            args=json.loads(prompt('Arguments JSON',json.dumps(old.get('args',[]) if old else [])))
            if not isinstance(args,list) or not all(isinstance(v,str) for v in args): raise ValueError('Expected string array')
        if old:
            if core.owned_pid(old): raise ValueError('Stop instance before editing')
            old.update(name=name,port=port,args=args)
        else:
            service=core.add_service(registry,source['file'],port,args)
            service.update(name=name,source=next(k for k,v in sources.items() if v is source))
        core.save_registry(registry)
    screen.keypad(True)
    screen.timeout(500)
    while True:
        screen.erase()
        h,w=screen.getmaxyx()
        def line(y,value,attr=0):
            if y<h-1 and w>1: screen.addnstr(y,0,str(value),w-1,attr)
        line(0,'MCP CONTROL PANEL '+core.VERSION,curses.A_BOLD)
        line(1,'  '.join(('['+v+']' if i==tab else v) for i,v in enumerate(('Instances','Sources','Catalog'))))
        try:
            rows=services if tab==0 else list(sources.values()) if tab==1 else catalog()
        except Exception as e:
            rows=[];message=str(e)
        selected=max(0,min(selected,len(rows)-1))
        offset=max(0,selected-max(0,h-6))
        for i,row in enumerate(rows[offset:offset+max(0,h-5)],offset):
            label=row.get('name','')
            if tab==0: label+=f"  {row['port']}  {core.status(row)}"
            if tab==1: label+='  '+row.get('version','')
            line(3+i-offset,label,curses.A_REVERSE if i==selected else 0)
        line(h-3,message)
        line(h-2,('A add E edit S start T stop R restart D delete L logs' if tab==0 else 'A install N new instance U update' if tab==1 else 'Enter install R refresh')+' | Tab Q quit')
        screen.refresh()
        k=screen.getch()
        if k in (ord('q'),27): return
        if k==9: tab=(tab+1)%3;selected=0;continue
        if k==curses.KEY_UP: selected-=1;continue
        if k==curses.KEY_DOWN: selected+=1;continue
        row=rows[selected] if rows else None
        try:
            if tab==0:
                if k==ord('a'):
                    tab=1;selected=0
                elif row and k==ord('e'): configure(sources[row['source']],row)
                elif row and k in map(ord,'strd'):
                    if k==ord('d') and prompt('Delete instance? [y/N]').lower()!='y': continue
                    {ord('s'):core.start_service,ord('t'):core.stop_service,ord('r'):core.restart_service,ord('d'):core.delete_service}[k](row,registry)
                elif row and k==ord('l'):
                    show_logs(row)
            elif tab==1:
                if k==ord('a'): install(prompt('GitHub URL'))
                elif row and k in (ord('n'),10): configure(row)
                elif row and k==ord('u'): update_source(row)
            elif tab==2:
                if k==ord('r'):
                    with urllib.request.urlopen('https://raw.githubusercontent.com/Th3Hypn0tist/MCP-ControlPanel/main/catalog.json',timeout=15) as response:
                        data=json.loads(response.read(1048576))
                    if not isinstance(data.get('sources'),list): raise ValueError('Invalid catalog')
                    tmp=catalog_path.with_suffix('.tmp')
                    tmp.write_text(json.dumps(data,indent=2)+'\n')
                    tmp.replace(catalog_path)
                elif row and k==10: install(row['repository'])
            if k!=-1: message=''
        except Exception as e: message=str(e)
if __name__=='__main__':
    import panel
    with panel.single_panel():
        run(panel)
