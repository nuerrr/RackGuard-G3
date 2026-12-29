import sys, re, tempfile, json, http.client, threading, queue
from pathlib import Path
from configure_telegram import save_private_settings,telegram_settings_path

def normal(raw):
    key=raw.strip().strip('"\'').strip()
    if len(key)%2==0 and key[:len(key)//2]==key[len(key)//2:]:
        return '',"The key appears twice. Click Paste once to replace it."
    if not re.fullmatch(r'(?:AQ\.|AIza)[a-zA-Z0-9._~+/=-]{20,8192}',key):
        return '',"Use Copy key in Google AI Studio, then click Paste here."
    return key,''

def verify(key):
    connection=http.client.HTTPSConnection("generativelanguage.googleapis.com",timeout=10)
    try:
        connection.request("GET","/v1beta/models?pageSize=100",headers={"x-goog-api-key":key})
        response=connection.getresponse()
        if response.status==200 and json.loads(response.read()).get("models"):
            return ''
        if response.status in (400,401):
            return "Google rejected this key. If new, wait one minute and retry."
        return "Google returned HTTP %d. Check access and retry."%response.status
    except Exception:
        return "Could not reach Google. Check your internet and retry."
    finally:
        connection.close()

def load(path):
    original=path.read_bytes()
    settings=dict(line.split('=',1) for line in original.decode('utf-8-sig').splitlines() if line.strip())
    if not settings.get('TELEGRAM_TOKEN') or not settings.get('TELEGRAM_CHAT_ID'):
        raise ValueError()
    return original,settings

def save(path,orig,settings,key):
    if path.read_bytes()!=orig:
        raise ValueError()
    save_private_settings(path,dict(settings, AI_API_KEY=key, AI_PROVIDER="gemini", AI_MODEL=settings.get("AI_MODEL") if settings.get("AI_PROVIDER") == "gemini" and settings.get("AI_MODEL") else "gemini-flash-lite-latest"))

def main():
    import tkinter as tk
    from tkinter import ttk
    root=tk.Tk()
    root.withdraw()
    root.title("RackGuard | Gemini key")
    root.resizable(False,False)
    box=ttk.Frame(root,padding=20)
    box.pack()
    ttk.Label(box,text="Connect Gemini to RackGuard",font=("Segoe UI",15,"bold")).pack(anchor='w')
    ttk.Label(box,text="Copy your key in Google AI Studio. Click Paste once below.",font=("Segoe UI",10)).pack(anchor='w',pady=7)
    row=ttk.Frame(box)
    row.pack(fill='x',pady=4)
    value=tk.StringVar()
    field=ttk.Entry(row,show="*",textvariable=value,width=40,font=("Segoe UI",11),exportselection=False)
    field.pack(side='left',fill='x',expand=True)
    note=tk.StringVar(value="Waiting for your key.")
    def count(*args):
        note.set(str(len(value.get().strip()))+" characters entered." if value.get().strip() else "Waiting for your key.")
    value.trace_add("write",count)
    def paste(event=None):
        if not field.instate(['disabled']):
            try:
                raw=root.clipboard_get()
                if len(raw)>8200 or not raw.strip():
                    raise ValueError()
                value.set(raw.strip())
                field.icursor('end')
            except Exception:
                note.set("Copy the key again in Google AI Studio, then click Paste.")
        return "break"
    field.bind('<<Paste>>',paste)
    pasteBtn=ttk.Button(row,text="Paste",command=paste)
    pasteBtn.pack(side='left',padx=(10,0))
    ttk.Label(box,textvariable=note,foreground="#164967",wraplength=430,justify="left",font=("Segoe UI",10)).pack(anchor='w',pady=8)
    ttk.Label(box,text="Only Google receives the key for verification. No rack readings are sent.",wraplength=425).pack(anchor='w')
    buttons=ttk.Frame(box)
    buttons.pack(fill='x',pady=(14,0))
    close=ttk.Button(buttons,text="Close",command=root.destroy)
    close.pack(side='left')
    def block(state):
        for item in (field,pasteBtn,submit):
            item.state([state])
    def check():
        if submit.instate(['disabled']):return
        key,err=normal(value.get())
        if err:
            note.set(err)
            return
        block('disabled')
        note.set("Checking the key with Google...")
        result=queue.Queue()
        def work():
            try:
                path=telegram_settings_path()
                orig,settings=load(path)
                err=verify(key)
                result.put((err,path,orig,settings))
            except Exception:
                result.put(("Check your saved Telegram settings. No changes made.",None,None,None))
        def finish():
            if result.empty():
                root.after(100,finish)
                return
            err,path,orig,settings=result.get_nowait()
            if not err:
                try:
                    save(path,orig,settings,key)
                    value.set("")
                    note.set("Google accepted the key. Saved privately. Gemini will load on the next Live start. Keep the current demo running.")
                    close.focus_set()
                    return
                except Exception:
                    err="Could not save. Check the private settings and retry."
            block('!disabled')
            note.set(err)
        threading.Thread(target=work,daemon=True).start()
        root.after(100,finish)
    submit=ttk.Button(buttons,text="Verify and save",command=check)
    submit.pack(side='right')
    root.bind("<Return>",lambda e:check())
    if '--check' in sys.argv:
        assert load(telegram_settings_path())
        for prefix in ("AQ.","AIza"):
            sample=prefix+"a"*450
            assert normal(" "+sample+" ")[0]==sample
            assert not normal(sample*2)[0]
            value.set(sample)
            assert field.cget("show") and field.get()==sample
        assert not normal("12345678:"+"a"*40)[0]
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"test.env"
            p.write_text("TELEGRAM_TOKEN=test\nTELEGRAM_CHAT_ID=-1\n")
            orig,settings=load(p)
            save(p,orig,settings,sample)
            assert p.read_text().splitlines()==["TELEGRAM_TOKEN=test","TELEGRAM_CHAT_ID=-1","AI_API_KEY="+sample,"AI_PROVIDER=gemini","AI_MODEL=gemini-flash-lite-latest"]
        root.destroy()
        print("Masked input and save tests passed")
        return
    root.deiconify()
    root.lift()
    root.attributes('-topmost',True)
    root.after(800,lambda:root.attributes('-topmost',False))
    field.focus_set()
    root.mainloop()
if __name__=="__main__":
    main()
