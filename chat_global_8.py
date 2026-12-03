import os
import re
import uuid
import sqlite3
from datetime import datetime

from flask import (
    Flask, request, session, redirect, url_for,
    render_template_string, jsonify, send_from_directory
)
from flask_socketio import SocketIO, emit, join_room
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = "CHANGE-THIS-TO-A-LONG-RANDOM-SECRET-BEFORE-HOSTING"
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
socketio = SocketIO(app, cors_allowed_origins=None)

DB = "chat_users.db"
MEDIA_FOLDER = "uploads"
AVATAR_FOLDER = "avatars"
os.makedirs(MEDIA_FOLDER, exist_ok=True)
os.makedirs(AVATAR_FOLDER, exist_ok=True)

IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
VIDEO_EXTENSIONS = {"mp4", "webm", "ogg"}
AUDIO_EXTENSIONS = {"webm", "ogg", "m4a", "mp3", "wav"}
online = {}


def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def setup():
    con = db()
    con.execute("""CREATE TABLE IF NOT EXISTS users (
        username TEXT PRIMARY KEY, password_hash TEXT)""")
    user_cols = [r["name"] for r in con.execute("PRAGMA table_info(users)")]
    if "password_hash" not in user_cols:
        con.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
        if "password" in user_cols:
            con.execute("UPDATE users SET password_hash=password")

    con.execute("""CREATE TABLE IF NOT EXISTS friends (
        username TEXT, friend TEXT, UNIQUE(username, friend))""")
    con.execute("""CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender TEXT, recipient TEXT, message TEXT, created_at TEXT,
        media_type TEXT DEFAULT '', media_url TEXT DEFAULT '')""")
    msg_cols = [r["name"] for r in con.execute("PRAGMA table_info(messages)")]
    if "media_type" not in msg_cols:
        con.execute("ALTER TABLE messages ADD COLUMN media_type TEXT DEFAULT ''")
    if "media_url" not in msg_cols:
        con.execute("ALTER TABLE messages ADD COLUMN media_url TEXT DEFAULT ''")

    con.execute("""CREATE TABLE IF NOT EXISTS groups_chat (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, owner TEXT NOT NULL, created_at TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS group_members (
        group_id INTEGER, username TEXT, UNIQUE(group_id, username))""")
    con.execute("""CREATE TABLE IF NOT EXISTS group_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id INTEGER, sender TEXT, message TEXT, created_at TEXT,
        media_type TEXT DEFAULT '', media_url TEXT DEFAULT '')""")
    group_cols = [r["name"] for r in con.execute("PRAGMA table_info(group_messages)")]
    if "media_type" not in group_cols:
        con.execute("ALTER TABLE group_messages ADD COLUMN media_type TEXT DEFAULT ''")
    if "media_url" not in group_cols:
        con.execute("ALTER TABLE group_messages ADD COLUMN media_url TEXT DEFAULT ''")

    con.execute("""CREATE TABLE IF NOT EXISTS profiles (
        username TEXT PRIMARY KEY,
        display_name TEXT NOT NULL DEFAULT '',
        bio TEXT NOT NULL DEFAULT '',
        avatar TEXT NOT NULL DEFAULT '')""")
    con.commit()
    con.close()


setup()


def logged_in():
    return session.get("username")


def are_friends(a, b, con):
    return con.execute(
        "SELECT 1 FROM friends WHERE username=? AND friend=?", (a, b)
    ).fetchone() is not None


def is_group_member(group_id, username, con):
    return con.execute(
        "SELECT 1 FROM group_members WHERE group_id=? AND username=?",
        (group_id, username)
    ).fetchone() is not None


def group_room(group_id):
    return "group_" + str(group_id)


def profile_data(username, con):
    row = con.execute(
        "SELECT display_name, bio, avatar FROM profiles WHERE username=?",
        (username,)
    ).fetchone()
    if not row:
        return {"username": username, "display_name": username,
                "bio": "", "avatar_url": ""}
    return {
        "username": username,
        "display_name": row["display_name"] or username,
        "bio": row["bio"] or "",
        "avatar_url": ("/avatars/" + row["avatar"]) if row["avatar"] else ""
    }


def save_upload(file, allowed_extensions, folder):
    original = secure_filename(file.filename or "")
    if "." not in original:
        raise ValueError("Навъи файл нодуруст аст.")
    ext = original.rsplit(".", 1)[1].lower()
    if ext not in allowed_extensions:
        raise ValueError("Ин навъи файл иҷозат дода нашудааст.")
    filename = uuid.uuid4().hex + "." + ext
    file.save(os.path.join(folder, filename))
    return filename


PAGE = r"""
<!DOCTYPE html>
<html lang="tg">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CHAT PRO GLOBAL 8.0</title>
<script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>
<style>
*{box-sizing:border-box}
body{margin:0;background:#101827;color:white;font-family:Arial,sans-serif}
header{background:#17243a;padding:17px;text-align:center;font-size:22px;font-weight:bold;color:#42e8bd}
.container{max-width:1050px;margin:18px auto;padding:12px}
.panel{background:#1c2b43;padding:16px;border-radius:14px;margin-bottom:12px}
input,button,select,textarea{padding:12px;border:0;border-radius:9px;font-size:15px}
input,select,textarea{background:#263b58;color:white;width:100%;margin:5px 0}
textarea{min-height:65px;resize:vertical}
button{background:#19c99a;color:#071b1a;font-weight:bold;cursor:pointer;margin:4px}
button:hover{opacity:.86}
.layout{display:grid;grid-template-columns:270px 1fr;gap:12px}
#messages{height:360px;overflow-y:auto;background:#101c2d;padding:12px;border-radius:10px}
.msg{background:#293e5c;padding:10px;margin:8px 0;border-radius:10px;overflow-wrap:anywhere}
.mine{background:#087e68;margin-left:12%}
.media{display:block;max-width:100%;max-height:290px;margin-top:8px;border-radius:10px}
audio.media{width:100%;max-width:320px;height:45px}
.small{font-size:12px;color:#b7c8dc;margin-top:6px}
.friend,.group-button{display:block;width:100%;text-align:left;background:#293d59;color:white}
.group-button{background:#394568}
#status{color:#42e8bd}
#notice,#recordStatus{color:#ffdb70;min-height:22px;margin:5px 0}
.file-help{color:#b7c8dc;font-size:12px}
select[multiple]{min-height:110px}
hr{border:0;border-top:1px solid #40516b;margin:17px 0}
.avatar-row{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.avatar-preview{width:88px;height:88px;border-radius:50%;object-fit:cover;background:#263b58;border:2px solid #42e8bd}
.record-button{background:#ffcf60}.stop-button{background:#ff7777}
@media(max-width:680px){.layout{grid-template-columns:1fr}#messages{height:43vh}.container{margin:5px;padding:8px}}
</style>
</head>
<body>
<header>🌍 CHAT PRO GLOBAL 8.0</header>
<div class="container">
  <div class="panel">
    <span id="profileGreeting">Салом, <b>{{ username }}</b>!</span>
    <span id="status"> ● Пайваст шуд</span>
    <button onclick="location.href='/logout'">Баромадан</button>
  </div>

  <div class="panel">
    <h3>👤 Профили ман</h3>
    <div class="avatar-row">
      <img id="myAvatar" class="avatar-preview" alt="Аватари ман" style="display:none">
      <div id="avatarPlaceholder" class="avatar-preview" style="display:flex;align-items:center;justify-content:center;font-size:36px">👤</div>
      <div style="flex:1;min-width:180px">
        <label>Номи намоишӣ</label>
        <input id="displayName" maxlength="30" placeholder="Номи ту">
        <label>Дар бораи худ</label>
        <textarea id="profileBio" maxlength="200" placeholder="Каме дар бораи худ навис..."></textarea>
      </div>
    </div>
    <label>Акси профил</label>
    <input type="file" id="avatarFile" accept="image/png,image/jpeg,image/gif,image/webp">
    <button onclick="saveProfile()">💾 Нигоҳ доштани профил</button>
    <div class="small">Аккаунт ва номи воридшавӣ тағйир намеёбанд.</div>
    <div id="profileStatus"></div>
  </div>

  <div class="layout">
    <div>
      <div class="panel">
        <h3>👥 Ҷустуҷӯи дӯст</h3>
        <input id="search" placeholder="Номи корбар...">
        <button onclick="searchUsers()">Ҷустуҷӯ</button>
        <div id="results"></div>
      </div>
      <div class="panel">
        <h3>⭐ Дӯстони ман</h3>
        <div id="friends">Рӯйхат бор шуда истодааст...</div>
      </div>
      <div class="panel">
        <h3>👨‍👩‍👧‍👦 Сохтани гурӯҳ</h3>
        <input id="groupName" placeholder="Номи гурӯҳ">
        <p class="small">Барои интихоби чанд дӯст, Ctrl-ро нигоҳ дор.</p>
        <select id="groupMembers" multiple></select>
        <button onclick="createGroup()">+ Сохтани гурӯҳ</button>
        <hr>
        <h3>💬 Гурӯҳҳои ман</h3>
        <div id="groups">Ҳоло гурӯҳ надорӣ.</div>
      </div>
    </div>

    <div class="panel">
      <h3>💬 Чат</h3>
      <div id="chatTitle">Аввал дӯст ё гурӯҳ интихоб кун.</div>
      <div id="notice"></div>
      <div id="messages"></div>
      <input id="message" placeholder="Паёми худро навис..." onkeydown="if(event.key==='Enter')sendMessage()">
      <button onclick="sendMessage()">Фиристодан ➤</button>
      <hr>
      <h3>📎 Сурат ё видео</h3>
      <input type="file" id="mediaFile" accept="image/png,image/jpeg,image/gif,image/webp,video/mp4,video/webm,video/ogg">
      <button onclick="uploadMedia()">Фиристодани файл 📤</button>
      <div class="file-help">Сурат ва видео дар чати хусусӣ фиристода мешаванд. То 25 MB.</div>
      <hr>
      <h3>🎤 Паёми овозӣ</h3>
      <button class="record-button" id="startRecord" onclick="startRecording()">🔴 Оғози сабт</button>
      <button class="stop-button" id="stopRecord" onclick="stopRecording()" disabled>⏹ Қатъи сабт ва фиристодан</button>
      <div id="recordStatus"></div>
      <div class="file-help">Барои сабти овоз иҷозати микрофонро деҳ.</div>
    </div>
  </div>
</div>

<script>
const socket=io();
const me={{ username|tojson }};
let selectedType="";
let selected="";
let mediaRecorder=null;
let mediaStream=null;
let audioChunks=[];

function say(text){document.getElementById("notice").textContent=text;}

function addMessage(m){
  const box=document.getElementById("messages");
  const div=document.createElement("div");
  div.className="msg"+(m.sender===me?" mine":"");
  const name=document.createElement("b");
  name.textContent=m.sender+": ";
  div.appendChild(name);
  if(m.message){const body=document.createElement("span");body.textContent=m.message;div.appendChild(body);}
  if(m.media_url){
    let media=null;
    if(m.media_type==="image"){media=document.createElement("img");media.alt="Сурат";}
    if(m.media_type==="video"){media=document.createElement("video");media.controls=true;}
    if(m.media_type==="audio"){media=document.createElement("audio");media.controls=true;media.preload="none";}
    if(media){media.src=m.media_url;media.className="media";div.appendChild(media);}
  }
  const time=document.createElement("div");time.className="small";time.textContent=m.created_at||"";div.appendChild(time);
  box.appendChild(div);box.scrollTop=box.scrollHeight;
}

async function loadMyProfile(){
  try{
    const res=await fetch("/api/profile/me");
    if(!res.ok)return;
    const p=await res.json();
    document.getElementById("displayName").value=p.display_name||me;
    document.getElementById("profileBio").value=p.bio||"";
    document.getElementById("profileGreeting").textContent="Салом, "+(p.display_name||me)+"!";
    const img=document.getElementById("myAvatar");
    const placeholder=document.getElementById("avatarPlaceholder");
    if(p.avatar_url){img.src=p.avatar_url;img.style.display="block";placeholder.style.display="none";}
    else{img.style.display="none";placeholder.style.display="flex";}
  }catch(e){document.getElementById("profileStatus").textContent="Профил бор нашуд.";}
}

async function saveProfile(){
  const form=new FormData();
  form.append("display_name",document.getElementById("displayName").value.trim());
  form.append("bio",document.getElementById("profileBio").value.trim());
  const file=document.getElementById("avatarFile").files[0];
  if(file){
    if(file.size>5*1024*1024){document.getElementById("profileStatus").textContent="Акс бояд то 5 MB бошад.";return;}
    form.append("avatar",file);
  }
  const status=document.getElementById("profileStatus");
  status.textContent="Профил нигоҳ дошта мешавад...";
  try{
    const res=await fetch("/api/profile/me",{method:"POST",body:form});
    const data=await res.json();
    if(!res.ok){status.textContent=data.error||"Профил нигоҳ дошта нашуд.";return;}
    status.textContent="Профил нигоҳ дошта шуд! ✅";
    document.getElementById("avatarFile").value="";
    await loadMyProfile();
  }catch(e){status.textContent="Хатои пайвастшавӣ.";}
}

async function loadFriends(){
  const res=await fetch("/api/friends");
  const data=await res.json();
  const box=document.getElementById("friends");
  const select=document.getElementById("groupMembers");
  box.replaceChildren();select.replaceChildren();
  if(!data.length){box.textContent="Ҳоло дӯст надорӣ.";return;}
  data.forEach(f=>{
    const b=document.createElement("button");b.className="friend";
    b.textContent="👤 "+f.username+(f.online?" 🟢 Онлайн":" ⚪ Офлайн");
    b.onclick=()=>openChat(f.username);box.appendChild(b);
    const option=document.createElement("option");option.value=f.username;option.textContent=f.username;select.appendChild(option);
  });
}

async function searchUsers(){
  const q=document.getElementById("search").value;
  const res=await fetch("/api/search?q="+encodeURIComponent(q));
  const data=await res.json();
  const box=document.getElementById("results");box.replaceChildren();
  if(!data.length){box.textContent="Корбар ёфт нашуд.";return;}
  data.forEach(u=>{
    const div=document.createElement("div");
    div.textContent=u.username+(u.online?" 🟢 онлайн ":" ⚪ офлайн ");
    const b=document.createElement("button");b.textContent="Илова ба дӯстҳо";
    b.onclick=async()=>{
      const r=await fetch("/api/add_friend",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({username:u.username})});
      const d=await r.json();say(d.message);loadFriends();
    };
    div.appendChild(b);box.appendChild(div);
  });
}

async function loadGroups(){
  const res=await fetch("/api/groups");const data=await res.json();
  const box=document.getElementById("groups");box.replaceChildren();
  if(!data.length){box.textContent="Ҳоло гурӯҳ надорӣ.";return;}
  data.forEach(g=>{
    const b=document.createElement("button");b.className="group-button";
    b.textContent="👥 "+g.name+" ("+g.member_count+" нафар)";
    b.onclick=()=>openGroup(g.id,g.name);box.appendChild(b);
  });
}

async function createGroup(){
  const name=document.getElementById("groupName").value.trim();
  const select=document.getElementById("groupMembers");
  const members=Array.from(select.selectedOptions).map(o=>o.value);
  if(!name){say("Аввал номи гурӯҳро навис.");return;}
  if(!members.length){say("Ақаллан як дӯст интихоб кун.");return;}
  const res=await fetch("/api/groups/create",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name,members})});
  const data=await res.json();
  if(!res.ok){say(data.error||"Гурӯҳ сохта нашуд.");return;}
  document.getElementById("groupName").value="";
  Array.from(select.options).forEach(o=>o.selected=false);
  socket.emit("join_group",{group_id:data.id});
  await loadGroups();await openGroup(data.id,data.name);say("Гурӯҳ сохта шуд!");
}

async function openChat(username){
  selectedType="private";selected=username;
  document.getElementById("chatTitle").textContent="Чати хусусӣ бо "+username;
  document.getElementById("messages").replaceChildren();
  const res=await fetch("/api/history/"+encodeURIComponent(username));const data=await res.json();
  if(data.error){say(data.error);return;}data.forEach(addMessage);say("");
}

async function openGroup(groupId,groupName){
  selectedType="group";selected=groupId;
  socket.emit("join_group",{group_id:groupId});
  document.getElementById("chatTitle").textContent="👥 Гурӯҳ: "+groupName;
  document.getElementById("messages").replaceChildren();
  const res=await fetch("/api/groups/"+groupId+"/history");const data=await res.json();
  if(data.error){say(data.error);return;}data.forEach(addMessage);say("");
}

function sendMessage(){
  const input=document.getElementById("message");const message=input.value.trim();
  if(!selectedType){say("Аввал дӯст ё гурӯҳ интихоб кун.");return;}
  if(!message)return;
  if(selectedType==="private")socket.emit("private_message",{recipient:selected,message});
  else socket.emit("group_message",{group_id:selected,message});
  input.value="";
}

async function uploadMedia(){
  if(selectedType!=="private"){say("Сурату видео ҳоло танҳо дар чати хусусӣ фиристода мешаванд.");return;}
  const file=document.getElementById("mediaFile").files[0];
  if(!file){say("Аввал файл интихоб кун.");return;}
  if(file.size>25*1024*1024){say("Файл аз 25 MB калон аст.");return;}
  const form=new FormData();form.append("file",file);form.append("recipient",selected);
  form.append("message",document.getElementById("message").value.trim());
  say("Файл фиристода мешавад...");
  try{
    const res=await fetch("/api/upload",{method:"POST",body:form});const data=await res.json();
    if(!res.ok){say(data.error||"Фиристодани файл нашуд.");return;}
    say("Файл фиристода шуд!");document.getElementById("mediaFile").value="";document.getElementById("message").value="";
  }catch(e){say("Хатои пайвастшавӣ.");}
}

async function startRecording(){
  const status=document.getElementById("recordStatus");
  if(!selectedType){status.textContent="Аввал дӯст ё гурӯҳ интихоб кун.";return;}
  if(!navigator.mediaDevices||!navigator.mediaDevices.getUserMedia||!window.MediaRecorder){status.textContent="Браузер сабти овозро дастгирӣ намекунад.";return;}
  try{
    status.textContent="Микрофон кушода мешавад...";
    mediaStream=await navigator.mediaDevices.getUserMedia({audio:true});
    let options={};
    if(MediaRecorder.isTypeSupported("audio/webm;codecs=opus"))options.mimeType="audio/webm;codecs=opus";
    else if(MediaRecorder.isTypeSupported("audio/ogg;codecs=opus"))options.mimeType="audio/ogg;codecs=opus";
    mediaRecorder=new MediaRecorder(mediaStream,options);audioChunks=[];
    mediaRecorder.ondataavailable=e=>{if(e.data&&e.data.size)audioChunks.push(e.data);};
    mediaRecorder.onstop=async()=>{
      const mime=mediaRecorder.mimeType||"audio/webm";
      const ext=mime.includes("ogg")?"ogg":mime.includes("mp4")?"m4a":"webm";
      const blob=new Blob(audioChunks,{type:mime});
      mediaStream.getTracks().forEach(t=>t.stop());mediaStream=null;
      status.textContent="Сабт тайёр шуд. Фиристода мешавад...";
      await uploadAudio(blob,ext);
    };
    mediaRecorder.start();
    document.getElementById("startRecord").disabled=true;
    document.getElementById("stopRecord").disabled=false;
    status.textContent="🔴 Микрофон кор мекунад! Гап зан.";
  }catch(e){status.textContent="ХАТО: "+e.name+" — "+e.message;}
}

function stopRecording(){
  if(mediaRecorder&&mediaRecorder.state==="recording"){
    mediaRecorder.stop();
    document.getElementById("startRecord").disabled=false;
    document.getElementById("stopRecord").disabled=true;
  }
}

async function uploadAudio(blob,extension){
  try{
    const form=new FormData();form.append("file",blob,"voice."+extension);form.append("target_type",selectedType);
    if(selectedType==="private")form.append("recipient",selected);else form.append("group_id",selected);
    const res=await fetch("/api/upload_audio",{method:"POST",body:form});const data=await res.json();
    if(!res.ok){document.getElementById("recordStatus").textContent=data.error||"Овоз фиристода нашуд.";return;}
    document.getElementById("recordStatus").textContent="🎤 Паёми овозӣ фиристода шуд!";
  }catch(e){document.getElementById("recordStatus").textContent="Хатои пайвастшавӣ.";}
}

socket.on("private_message",m=>{
  const belongs=selectedType==="private"&&((m.sender===me&&m.recipient===selected)||(m.sender===selected&&m.recipient===me));
  if(belongs)addMessage(m);else if(m.recipient===me)say("🔔 Паёми нав аз "+m.sender);
});
socket.on("group_message",m=>{
  if(selectedType==="group"&&Number(selected)===Number(m.group_id))addMessage(m);
  else if(m.sender!==me)say("🔔 Паёми нав дар гурӯҳи "+m.group_name);
});
socket.on("group_invite",d=>{socket.emit("join_group",{group_id:d.group_id});loadGroups();say("Туро ба гурӯҳи "+d.name+" илова карданд!");});
socket.on("message_error",d=>say(d.message));
socket.on("online_update",()=>loadFriends());
socket.on("connect",()=>{document.getElementById("status").textContent=" ● Онлайн";loadGroups();});
socket.on("disconnect",()=>{document.getElementById("status").textContent=" ● Пайваст нест";});

loadMyProfile();loadFriends();loadGroups();
</script>
</body>
</html>
"""

AUTH = """
<!DOCTYPE html><html><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CHAT PRO</title>
<style>
body{background:#101827;color:white;font-family:Arial;text-align:center;padding:30px}
.box{background:#1c2b43;padding:25px;border-radius:15px;max-width:380px;margin:auto}
input,button{padding:13px;margin:7px;width:95%;border:0;border-radius:8px}
button{background:#19c99a;font-weight:bold;cursor:pointer}a{color:#42e8bd}
</style></head><body><div class="box">
<h2>🌍 CHAT PRO GLOBAL</h2><h3>{{ title }}</h3>
{% if error %}<p style="color:#ff8080">{{ error }}</p>{% endif %}
<form method="post"><input name="username" placeholder="Номи корбар" required>
<input name="password" type="password" placeholder="Парол" required>
<button type="submit">{{ title }}</button></form><p>{{ link|safe }}</p>
</div></body></html>
"""


@app.route("/")
def home():
    if not logged_in():
        return redirect(url_for("login"))
    return render_template_string(PAGE, username=logged_in())


@app.route("/register", methods=["GET", "POST"])
def register():
    error = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", username):
            error = "Ном бояд 3 то 20 ҳарф ё рақам бошад."
        elif len(password) < 8:
            error = "Парол бояд камаш 8 аломат бошад."
        else:
            con = db()
            try:
                con.execute("INSERT INTO users(username,password_hash) VALUES(?,?)",
                            (username, generate_password_hash(password)))
                con.commit()
                session["username"] = username
                return redirect(url_for("home"))
            except sqlite3.IntegrityError:
                error = "Ин ном аллакай истифода шудааст."
            finally:
                con.close()
    return render_template_string(AUTH, title="Сохтани аккаунт", error=error,
                                   link='Аккаунт дорӣ? <a href="/login">Даромад</a>')


@app.route("/login", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        con = db()
        row = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        con.close()
        if row and row["password_hash"] and check_password_hash(row["password_hash"], password):
            session["username"] = username
            return redirect(url_for("home"))
        error = "Ном ё парол нодуруст аст."
    return render_template_string(AUTH, title="Даромад", error=error,
                                   link='Аккаунт надорӣ? <a href="/register">Сабти ном</a>')


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/api/profile/me", methods=["GET", "POST"])
def my_profile():
    username = logged_in()
    if not username:
        return jsonify({"error": "Аввал ворид шав."}), 401
    con = db()
    if request.method == "GET":
        data = profile_data(username, con)
        con.close()
        return jsonify(data)

    display_name = request.form.get("display_name", "").strip()
    bio = request.form.get("bio", "").strip()
    if not display_name:
        display_name = username
    if len(display_name) > 30 or len(bio) > 200:
        con.close()
        return jsonify({"error": "Ном то 30 ва маълумот то 200 аломат бошад."}), 400

    old = con.execute("SELECT avatar FROM profiles WHERE username=?", (username,)).fetchone()
    avatar = old["avatar"] if old else ""
    avatar_file = request.files.get("avatar")
    if avatar_file and avatar_file.filename:
        try:
            new_avatar = save_upload(avatar_file, IMAGE_EXTENSIONS, AVATAR_FOLDER)
        except ValueError as e:
            con.close()
            return jsonify({"error": str(e)}), 400
        avatar = new_avatar

    con.execute("""INSERT INTO profiles(username,display_name,bio,avatar)
        VALUES(?,?,?,?) ON CONFLICT(username) DO UPDATE SET
        display_name=excluded.display_name,bio=excluded.bio,avatar=excluded.avatar""",
        (username, display_name, bio, avatar))
    con.commit()
    data = profile_data(username, con)
    con.close()
    return jsonify({"ok": True, "profile": data})


@app.route("/avatars/<path:filename>")
def avatar_file(filename):
    if not logged_in():
        return "Аввал ворид шав.", 401
    return send_from_directory(AVATAR_FOLDER, os.path.basename(filename))


@app.route("/api/search")
def search():
    if not logged_in():
        return jsonify([])
    q = request.args.get("q", "").strip()
    con = db()
    rows = con.execute("SELECT username FROM users WHERE username LIKE ? AND username!=? LIMIT 20",
                       ("%" + q + "%", logged_in())).fetchall()
    con.close()
    online_users = set(online.values())
    return jsonify([{"username": r["username"], "online": r["username"] in online_users} for r in rows])


@app.route("/api/add_friend", methods=["POST"])
def add_friend():
    if not logged_in():
        return jsonify({"message": "Аввал ворид шав."}), 401
    target = (request.json or {}).get("username", "").strip()
    if target == logged_in():
        return jsonify({"message": "Худатро илова карда намешавад."})
    con = db()
    exists = con.execute("SELECT 1 FROM users WHERE username=?", (target,)).fetchone()
    if not exists:
        con.close()
        return jsonify({"message": "Корбар ёфт нашуд."})
    con.execute("INSERT OR IGNORE INTO friends VALUES(?,?)", (logged_in(), target))
    con.execute("INSERT OR IGNORE INTO friends VALUES(?,?)", (target, logged_in()))
    con.commit()
    con.close()
    return jsonify({"message": "Ба рӯйхати дӯстҳо илова шуд!"})


@app.route("/api/friends")
def friends():
    if not logged_in():
        return jsonify([])
    con = db()
    rows = con.execute("SELECT friend AS username FROM friends WHERE username=? ORDER BY friend",
                       (logged_in(),)).fetchall()
    con.close()
    online_users = set(online.values())
    return jsonify([{"username": r["username"], "online": r["username"] in online_users} for r in rows])


@app.route("/api/history/<username>")
def history(username):
    if not logged_in():
        return jsonify({"error": "Аввал ворид шав."}), 401
    con = db()
    if not are_friends(logged_in(), username, con):
        con.close()
        return jsonify({"error": "Ин корбар дӯсти ту нест."}), 403
    rows = con.execute("""SELECT sender,recipient,message,created_at,media_type,media_url
        FROM messages WHERE (sender=? AND recipient=?) OR (sender=? AND recipient=?) ORDER BY id""",
        (logged_in(), username, username, logged_in())).fetchall()
    con.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/upload", methods=["POST"])
def upload_media():
    if not logged_in():
        return jsonify({"error": "Аввал ворид шав."}), 401
    recipient = request.form.get("recipient", "").strip()
    caption = request.form.get("message", "").strip()
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "Файл интихоб нашудааст."}), 400
    if len(caption) > 2000:
        return jsonify({"error": "Матн хеле дароз аст."}), 400
    original = secure_filename(file.filename)
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext in IMAGE_EXTENSIONS:
        media_type = "image"
    elif ext in VIDEO_EXTENSIONS:
        media_type = "video"
    else:
        return jsonify({"error": "Навъи файл иҷозат дода нашудааст."}), 400
    con = db()
    if not are_friends(logged_in(), recipient, con):
        con.close()
        return jsonify({"error": "Аввал корбарро ба дӯстҳо илова кун."}), 403
    exists = con.execute("SELECT 1 FROM users WHERE username=?", (recipient,)).fetchone()
    if not exists:
        con.close()
        return jsonify({"error": "Корбар ёфт нашуд."}), 404
    try:
        filename = save_upload(file, IMAGE_EXTENSIONS | VIDEO_EXTENSIONS, MEDIA_FOLDER)
    except ValueError as e:
        con.close()
        return jsonify({"error": str(e)}), 400
    media_url = "/media/" + filename
    created = datetime.now().strftime("%Y-%m-%d %H:%M")
    con.execute("""INSERT INTO messages(sender,recipient,message,created_at,media_type,media_url)
        VALUES(?,?,?,?,?,?)""", (logged_in(), recipient, caption, created, media_type, media_url))
    con.commit()
    con.close()
    payload = {"sender": logged_in(), "recipient": recipient, "message": caption,
               "created_at": created, "media_type": media_type, "media_url": media_url}
    socketio.emit("private_message", payload, to=recipient)
    socketio.emit("private_message", payload, to=logged_in())
    return jsonify({"ok": True, "message": "Файл фиристода шуд!"})


@app.route("/api/upload_audio", methods=["POST"])
def upload_audio():
    if not logged_in():
        return jsonify({"error": "Аввал ворид шав."}), 401
    file = request.files.get("file")
    target_type = request.form.get("target_type", "")
    if not file or not file.filename:
        return jsonify({"error": "Сабти овоз ёфт нашуд."}), 400
    try:
        filename = save_upload(file, AUDIO_EXTENSIONS, MEDIA_FOLDER)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    media_url = "/media/" + filename
    created = datetime.now().strftime("%Y-%m-%d %H:%M")
    con = db()

    if target_type == "private":
        recipient = request.form.get("recipient", "").strip()
        if not are_friends(logged_in(), recipient, con):
            con.close(); os.remove(os.path.join(MEDIA_FOLDER, filename))
            return jsonify({"error": "Аввал дӯст илова кун."}), 403
        exists = con.execute("SELECT 1 FROM users WHERE username=?", (recipient,)).fetchone()
        if not exists:
            con.close(); os.remove(os.path.join(MEDIA_FOLDER, filename))
            return jsonify({"error": "Корбар ёфт нашуд."}), 404
        con.execute("""INSERT INTO messages(sender,recipient,message,created_at,media_type,media_url)
            VALUES(?,?, '', ?, 'audio', ?)""", (logged_in(), recipient, created, media_url))
        con.commit(); con.close()
        payload = {"sender": logged_in(), "recipient": recipient, "message": "",
                   "created_at": created, "media_type": "audio", "media_url": media_url}
        socketio.emit("private_message", payload, to=recipient)
        socketio.emit("private_message", payload, to=logged_in())

    elif target_type == "group":
        try:
            group_id = int(request.form.get("group_id", ""))
        except ValueError:
            con.close(); os.remove(os.path.join(MEDIA_FOLDER, filename))
            return jsonify({"error": "Гурӯҳ нодуруст аст."}), 400
        if not is_group_member(group_id, logged_in(), con):
            con.close(); os.remove(os.path.join(MEDIA_FOLDER, filename))
            return jsonify({"error": "Ту узви ин гурӯҳ нестӣ."}), 403
        group = con.execute("SELECT name FROM groups_chat WHERE id=?", (group_id,)).fetchone()
        if not group:
            con.close(); os.remove(os.path.join(MEDIA_FOLDER, filename))
            return jsonify({"error": "Гурӯҳ ёфт нашуд."}), 404
        con.execute("""INSERT INTO group_messages(group_id,sender,message,created_at,media_type,media_url)
            VALUES(?,?, '', ?, 'audio', ?)""", (group_id, logged_in(), created, media_url))
        con.commit(); con.close()
        payload = {"group_id": group_id, "group_name": group["name"], "sender": logged_in(),
                   "message": "", "created_at": created, "media_type": "audio", "media_url": media_url}
        socketio.emit("group_message", payload, to=group_room(group_id))
    else:
        con.close(); os.remove(os.path.join(MEDIA_FOLDER, filename))
        return jsonify({"error": "Навъи чат нодуруст аст."}), 400
    return jsonify({"ok": True, "message": "Овоз фиристода шуд!"})


@app.route("/media/<path:filename>")
def uploaded_file(filename):
    if not logged_in():
        return "Аввал ворид шав.", 401
    filename = os.path.basename(filename)
    media_url = "/media/" + filename
    con = db()
    private_allowed = con.execute("""SELECT 1 FROM messages
        WHERE media_url=? AND (sender=? OR recipient=?)""",
        (media_url, logged_in(), logged_in())).fetchone()
    group_allowed = con.execute("""SELECT 1 FROM group_messages gm
        JOIN group_members m ON m.group_id=gm.group_id
        WHERE gm.media_url=? AND m.username=?""",
        (media_url, logged_in())).fetchone()
    con.close()
    if not private_allowed and not group_allowed:
        return "Ин файл барои ин аккаунт дастрас нест.", 403
    return send_from_directory(MEDIA_FOLDER, filename)


@app.route("/api/groups")
def groups():
    if not logged_in():
        return jsonify([])
    con = db()
    rows = con.execute("""SELECT g.id,g.name,COUNT(gm.username) AS member_count
        FROM groups_chat g JOIN group_members mine ON mine.group_id=g.id
        LEFT JOIN group_members gm ON gm.group_id=g.id
        WHERE mine.username=? GROUP BY g.id,g.name ORDER BY g.id DESC""",
        (logged_in(),)).fetchall()
    con.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/groups/create", methods=["POST"])
def create_group():
    if not logged_in():
        return jsonify({"error": "Аввал ворид шав."}), 401
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    members = data.get("members", [])
    if not name or len(name) > 40:
        return jsonify({"error": "Номи гурӯҳ аз 1 то 40 аломат бошад."}), 400
    if not isinstance(members, list):
        return jsonify({"error": "Рӯйхати дӯстҳо нодуруст аст."}), 400
    members = list(dict.fromkeys(str(x).strip() for x in members if str(x).strip()))
    members = [x for x in members if x != logged_in()]
    if not members:
        return jsonify({"error": "Ақаллан як дӯст интихоб кун."}), 400
    if len(members) > 30:
        return jsonify({"error": "Дар гурӯҳ то 30 дӯст интихоб кун."}), 400
    con = db()
    for member in members:
        if not are_friends(logged_in(), member, con):
            con.close()
            return jsonify({"error": member + " дар рӯйхати дӯстони ту нест."}), 400
    created = datetime.now().strftime("%Y-%m-%d %H:%M")
    cur = con.execute("INSERT INTO groups_chat(name,owner,created_at) VALUES(?,?,?)",
                      (name, logged_in(), created))
    group_id = cur.lastrowid
    for member in [logged_in()] + members:
        con.execute("INSERT INTO group_members(group_id,username) VALUES(?,?)", (group_id, member))
    con.commit(); con.close()
    for member in members:
        socketio.emit("group_invite", {"group_id": group_id, "name": name}, to=member)
    return jsonify({"ok": True, "id": group_id, "name": name})


@app.route("/api/groups/<int:group_id>/history")
def group_history(group_id):
    if not logged_in():
        return jsonify({"error": "Аввал ворид шав."}), 401
    con = db()
    if not is_group_member(group_id, logged_in(), con):
        con.close()
        return jsonify({"error": "Ту узви ин гурӯҳ нестӣ."}), 403
    rows = con.execute("""SELECT sender,message,created_at,media_type,media_url
        FROM group_messages WHERE group_id=? ORDER BY id""", (group_id,)).fetchall()
    con.close()
    return jsonify([dict(r) for r in rows])


@socketio.on("join_group")
def join_group_event(data):
    username = logged_in()
    if not username:
        return
    try:
        group_id = int((data or {}).get("group_id"))
    except (TypeError, ValueError):
        return
    con = db()
    allowed = is_group_member(group_id, username, con)
    con.close()
    if allowed:
        join_room(group_room(group_id))


@socketio.on("group_message")
def group_message_event(data):
    sender = logged_in()
    if not sender:
        return
    try:
        group_id = int((data or {}).get("group_id"))
    except (TypeError, ValueError):
        emit("message_error", {"message": "Гурӯҳ нодуруст аст."})
        return
    message = str((data or {}).get("message", "")).strip()
    if not message or len(message) > 2000:
        emit("message_error", {"message": "Паём холӣ аст ё хеле дароз."})
        return
    con = db()
    if not is_group_member(group_id, sender, con):
        con.close(); emit("message_error", {"message": "Ту узви ин гурӯҳ нестӣ."}); return
    group = con.execute("SELECT name FROM groups_chat WHERE id=?", (group_id,)).fetchone()
    if not group:
        con.close(); emit("message_error", {"message": "Гурӯҳ ёфт нашуд."}); return
    created = datetime.now().strftime("%Y-%m-%d %H:%M")
    con.execute("""INSERT INTO group_messages(group_id,sender,message,created_at,media_type,media_url)
        VALUES(?,?,?,?,'','')""", (group_id, sender, message, created))
    con.commit(); con.close()
    socketio.emit("group_message", {"group_id": group_id, "group_name": group["name"],
        "sender": sender, "message": message, "created_at": created,
        "media_type": "", "media_url": ""}, to=group_room(group_id))


@socketio.on("private_message")
def private_message_event(data):
    sender = logged_in()
    if not sender:
        return
    recipient = str((data or {}).get("recipient", "")).strip()
    message = str((data or {}).get("message", "")).strip()
    if not recipient or not message or len(message) > 2000:
        emit("message_error", {"message": "Паём холӣ аст ё хеле дароз."}); return
    con = db()
    if not are_friends(sender, recipient, con):
        con.close(); emit("message_error", {"message": "Аввал корбарро ба дӯстҳо илова кун."}); return
    exists = con.execute("SELECT 1 FROM users WHERE username=?", (recipient,)).fetchone()
    if not exists:
        con.close(); emit("message_error", {"message": "Корбар ёфт нашуд."}); return
    created = datetime.now().strftime("%Y-%m-%d %H:%M")
    con.execute("""INSERT INTO messages(sender,recipient,message,created_at,media_type,media_url)
        VALUES(?,?,?,?,'','')""", (sender, recipient, message, created))
    con.commit(); con.close()
    payload = {"sender": sender, "recipient": recipient, "message": message,
               "created_at": created, "media_type": "", "media_url": ""}
    socketio.emit("private_message", payload, to=recipient)
    socketio.emit("private_message", payload, to=sender)


@socketio.on("connect")
def connected():
    username = logged_in()
    if not username:
        return False
    join_room(username)
    online[request.sid] = username
    con = db()
    rows = con.execute("SELECT group_id FROM group_members WHERE username=?", (username,)).fetchall()
    con.close()
    for row in rows:
        join_room(group_room(row["group_id"]))
    socketio.emit("online_update", sorted(set(online.values())))


@socketio.on("disconnect")
def disconnected():
    online.pop(request.sid, None)
    socketio.emit("online_update", sorted(set(online.values())))


@app.errorhandler(413)
def file_too_large(error):
    return jsonify({"error": "Файл аз ҳад калон аст. Андозаи иҷозатшуда 25 MB мебошад."}), 413


if __name__ == "__main__":
    print("CHAT PRO GLOBAL 8.0 STARTED!")
    print("Open: http://127.0.0.1:5000")
    socketio.run(app, host="0.0.0.0", port=5000, debug=False)
