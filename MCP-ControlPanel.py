import curses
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
        curses.echo()
        screen.timeout(-1)
        try:
            screen.erase()
            screen.addstr(0,0,label)
            screen.addstr(1,0,str(default))
            screen.refresh()
            value=screen.getstr(2,0).decode()
            return value or str(default)
        finally:
            curses.noecho()
            screen.timeout(500)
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
        line(h-2,('A add E edit S start T stop R restart D delete L logs' if tab==0 else 'A install N new instance' if tab==1 else 'Enter install R refresh')+' | Tab Q quit')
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
                    p=core.logs_dir()/f"{row['port']}.log"
                    curses.def_prog_mode();curses.endwin()
                    try: subprocess.run(['less',str(p)])
                    finally: curses.reset_prog_mode();screen.refresh()
            elif tab==1:
                if k==ord('a'): install(prompt('GitHub URL'))
                elif row and k in (ord('n'),10): configure(row)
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
