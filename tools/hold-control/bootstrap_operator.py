#!/usr/bin/env python3
"""Run on the management admin host. Never prints a password, token or Secret YAML."""
import getpass
import json
import re
import secrets
import subprocess
import tempfile
from pathlib import Path

def run(*args, data=None):
 p=subprocess.run(args,input=data,text=True,capture_output=True)
 if p.returncode:raise SystemExit("Command failed: "+args[0]+" (credentials/output suppressed)")
 return p.stdout

context=run("kubectl","config","current-context").strip()
print("Target context:",context,"namespace: platform")
if input("Type the context name to confirm: ").strip()!=context:raise SystemExit("Cancelled")
existing=subprocess.run(["kubectl","-n","platform","get","secret","hold-operator","-o","name"],capture_output=True)
if existing.returncode==0:raise SystemExit("hold-operator already exists. Use a reviewed rotation procedure; do not overwrite it.")
user=input("Operator username: ").strip()
if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}",user):raise SystemExit("Invalid username")
password=getpass.getpass("Operator password (16+ characters): ")
if len(password)<16 or password!=getpass.getpass("Repeat password: "):raise SystemExit("Password mismatch or too short")
hashed=run("openssl","passwd","-apr1","-stdin",data=password+"\n").strip()
with tempfile.TemporaryDirectory(prefix="hold-operator-") as folder:
 root=Path(folder);root.chmod(0o700)
 for name,value in {"backend-token":secrets.token_hex(32),"htpasswd":user+":"+hashed+"\n"}.items():
  p=root/name;p.write_text(value);p.chmod(0o600)
 manifest=run("kubectl","-n","platform","create","secret","generic","hold-operator",
  "--from-file=backend-token="+str(root/"backend-token"),"--from-file=htpasswd="+str(root/"htpasswd"),"--dry-run=client","-o","json")
 run("kubectl","create","-f","-",data=manifest)
print("Created platform/hold-operator. Secret values were not printed. Sync only after the controller, Data views and app images are ready.")
