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
    services=registry['instances']
    catalog_path=core.base_dir()/'catalog.cache.json'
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
        p=core.logs_dir()/f"{row.get('id',row['port'])}.log"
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
        root=Path(source['checkout'])
        core.git(root,'fetch')
        old=core.git(root,'rev-parse','HEAD')
        new=core.git(root,'rev-parse','@{upstream}')
        if old!=new and prompt(f'Update {old[:8]} -> {new[:8]}? [y/N]').lower()=='y':
            core.update_source(registry,source['id'],new)
    def catalog():
        path=catalog_path if catalog_path.exists() else core.base_dir()/'catalog.json'
        return json.loads(path.read_text())['sources']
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
        if prompt('Install trusted code? [y/N]').lower()!='y': return
        if checkout.exists():
            remote=core.git(checkout,'remote','get-url','origin')
            if remote.removesuffix('.git').rstrip('/') != url.removesuffix('.git').rstrip('/'):
                raise ValueError('Existing checkout has a different origin')
            if Path(core.git(checkout,'rev-parse','--show-toplevel')).resolve()!=checkout.resolve():
                raise ValueError('Not a standalone checkout')
        else:
            subprocess.run(['git','clone','--',url,str(checkout)],check=True,capture_output=True)
        m,entry=core.manifest(checkout)
        if m['id'] in sources: raise ValueError('Source already registered')
        sources[m['id']]={'id':m['id'],'name':m['name'],'file':str(entry),'checkout':str(checkout),'repository':url,'version':m['version'],'revision':core.git(checkout,'rev-parse','HEAD')}
        core.save_registry(registry)
    def browse(value):
        current=Path(value or '~').expanduser().resolve()
        if not current.is_dir(): current=current.parent
        while not current.is_dir() and current!=current.parent: current=current.parent
        index=0
        while True:
            screen.erase()
            h,w=screen.getmaxyx()
            try:
                entries=[current.parent]+sorted(current.iterdir(),key=lambda p:(not p.is_dir(),p.name.lower()))
            except OSError:
                entries=[current.parent]
            index=max(0,min(index,len(entries)-1))
            offset=max(0,index-max(0,h-4))
            if h>2:
                screen.addnstr(0,0,str(current),max(1,w-1))
                screen.addnstr(1,0,'Enter: open/select  F2: use directory  Esc: back',max(1,w-1))
                for i,path in enumerate(entries[offset:offset+max(0,h-3)],offset):
                    label='..' if i==0 else path.name+('/' if path.is_dir() else '')
                    screen.addnstr(2+i-offset,0,label,max(1,w-1),curses.A_REVERSE if i==index else 0)
            screen.refresh()
            k=screen.getch()
            if k==27: return value
            if k==curses.KEY_F2: return str(current)
            if k==curses.KEY_UP: index-=1
            if k==curses.KEY_DOWN: index+=1
            if k in (10,13,curses.KEY_ENTER):
                path=entries[index]
                if path.is_dir(): current=path;index=0
                else: return str(path)

    def form(fields, running, submit):
        values=[str(field[1]) for field in fields]
        for i, (_, _, kind) in enumerate(fields):
            if isinstance(kind, list) and values[i] not in kind:
                values[i]=kind[0]
        index=0
        cursor=len(values[0])
        error=''
        screen.timeout(-1)
        try:
            while True:
                screen.erase()
                h,w=screen.getmaxyx()
                if h<7 or w<24:
                    screen.addnstr(0,0,'Resize terminal',max(1,w-1))
                    if screen.getch()==27: return
                    continue
                screen.addnstr(0,0,'Instance parameters',w-1,curses.A_BOLD)
                offset=max(0,index-(h-5)//2+1)
                for i,(label,_,kind) in enumerate(fields[offset:offset+(h-5)//2],offset):
                    y=1+2*(i-offset)
                    screen.addnstr(y,0,label,w-1)
                    start=max(0,cursor-w+3) if i==index else 0
                    screen.addnstr(y+1,0,values[i][start:],w-1,curses.A_REVERSE if i==index else 0)
                    if i==index: active=(y+1,cursor-start)
                screen.addnstr(h-3,0,error,w-1)
                screen.addnstr(h-2,0,'Tab: field  Left/Right: choice  F4: browse  Esc: cancel',w-1)
                screen.addnstr(h-1,0,'F2: Save & Restart' if running else 'F2: Save',w-1)
                screen.move(*active)
                screen.refresh()
                k=screen.get_wch()
                value=values[index]
                if k=='\x1b': return
                if k==curses.KEY_F2:
                    try:
                        submit(values)
                        return
                    except Exception as e:
                        error=str(e)
                    continue
                if k in ('\t','\n','\r',curses.KEY_DOWN,curses.KEY_UP,curses.KEY_BTAB):
                    index=(index+(-1 if k in (curses.KEY_UP,curses.KEY_BTAB) else 1))%len(fields)
                    cursor=len(values[index])
                elif isinstance(fields[index][2], list):
                    choices=fields[index][2]
                    if k in (curses.KEY_LEFT,curses.KEY_RIGHT,' '):
                        values[index]=choices[(choices.index(value)+(-1 if k==curses.KEY_LEFT else 1))%len(choices)]
                        cursor=len(values[index])
                elif k==curses.KEY_F4 and fields[index][2]=='path':
                    values[index]=browse(value);cursor=len(values[index])
                elif k==curses.KEY_LEFT: cursor=max(0,cursor-1)
                elif k==curses.KEY_RIGHT: cursor=min(len(value),cursor+1)
                elif k==curses.KEY_HOME: cursor=0
                elif k==curses.KEY_END: cursor=len(value)
                elif k in (curses.KEY_BACKSPACE,'\x7f','\b'):
                    if cursor: values[index]=value[:cursor-1]+value[cursor:];cursor-=1
                elif k==curses.KEY_DC: values[index]=value[:cursor]+value[cursor+1:]
                elif isinstance(k,str) and k.isprintable():
                    values[index]=value[:cursor]+k+value[cursor:];cursor+=1
        finally:
            screen.timeout(500)

    def configure(source,old=None):
        m,_=core.manifest(Path(source['checkout']))
        specs=m.get('arguments',[])
        fields=[('Instance name',old['name'] if old else source['name'],'text'),
                ('Port',old['port'] if old else core.suggest_port(registry),'text')]
        for i,arg in enumerate(specs):
            fields.append((arg['name']+(' *' if arg.get('required') else ''),
                           old['args'][i] if old and i<len(old['args']) else '',
                           arg['choices'] if arg.get('type')=='choice' else arg.get('type','text')))
        running=bool(old and core.owned_pid(old))
        def submit(values):
            name,port=values[0].strip(),int(values[1])
            args=core.instance_arguments(specs,values[2:],source['checkout'])
            if old:
                core.edit_service(old,registry,name=name,port=port,args=args,restart=running)
            else:
                core.add_service(registry,source['file'],port,args,name=name,source=source['id'])
        form(fields,running,submit)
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
        line(h-2,('A add E edit S start T stop R restart D delete L logs' if tab==0 else 'A install N new instance U update D remove' if tab==1 else 'Enter install R refresh')+' | Tab Q quit')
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
                elif row and k==ord('d') and prompt('Unregister source (keep files)? [y/N]').lower()=='y':
                    core.remove_source(registry,row['id'])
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
    panel.main()

