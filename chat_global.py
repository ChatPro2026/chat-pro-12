import os
import re
import uuid
import sqlite3
import secrets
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
active_calls = {}  # username -> {peer, call_id}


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
        group_id INTEGER, username TEXT, role TEXT DEFAULT 'member',
        UNIQUE(group_id, username))""")
    member_cols = [r["name"] for r in con.execute("PRAGMA table_info(group_members)")]
    if "role" not in member_cols:
        con.execute("ALTER TABLE group_members ADD COLUMN role TEXT DEFAULT 'member'")
    # Соҳиби ҳар гурӯҳи қаблӣ администратор мешавад.
    con.execute("""UPDATE group_members SET role='admin'
        WHERE EXISTS (SELECT 1 FROM groups_chat g
                      WHERE g.id=group_members.group_id
                      AND g.owner=group_members.username)""")
    con.execute("""CREATE TABLE IF NOT EXISTS group_invites (
        token TEXT PRIMARY KEY, group_id INTEGER NOT NULL,
        created_by TEXT NOT NULL, created_at TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1)""")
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


def group_role(group_id, username, con):
    row = con.execute(
        "SELECT role FROM group_members WHERE group_id=? AND username=?",
        (group_id, username)
    ).fetchone()
    return row["role"] if row else None


def is_group_admin(group_id, username, con):
    return group_role(group_id, username, con) == "admin"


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
<title>CHAT PRO GLOBAL 12.0</title>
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
.msg-actions{display:flex;gap:5px;flex-wrap:wrap;margin-top:7px}
.group-manage{border:1px solid #42536d;margin-top:10px}
.member-row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 0;border-bottom:1px solid #40516b;flex-wrap:wrap}
.member-actions{display:flex;gap:4px;flex-wrap:wrap}
.member-actions button{font-size:12px;padding:7px 9px}
.admin-button{background:#ffdc82}.remove-button{background:#ff8c8c;color:#351111}
.invite-row{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.invite-row input{flex:1;min-width:180px}
.msg-actions button{font-size:12px;padding:7px 9px;margin:0}
.edit-button{background:#ffdc82}.delete-button{background:#ff8c8c}
/* Реҷаи равшан */
body[data-theme="light"]{background:#f1f5fb;color:#152238}
body[data-theme="light"] header{background:#ffffff;color:#087e68;box-shadow:0 2px 10px #00000012}
body[data-theme="light"] .panel{background:#ffffff;box-shadow:0 2px 12px #15223812}
body[data-theme="light"] input,body[data-theme="light"] select,body[data-theme="light"] textarea{background:#e9eff7;color:#152238}
body[data-theme="light"] #messages{background:#edf2f8}
body[data-theme="light"] .msg{background:#e3eaf4;color:#152238}
body[data-theme="light"] .mine{background:#c9f1e5;color:#12372f}
body[data-theme="light"] .friend,body[data-theme="light"] .group-button{background:#e4ebf5;color:#152238}
body[data-theme="light"] .small,body[data-theme="light"] .file-help{color:#52647d}
body[data-theme="light"] hr{border-top-color:#d3dce8}
body[data-theme="light"] .avatar-preview{background:#e9eff7}
.theme-button{background:#42536d;color:white}
.notify-button{background:#ffe08a;color:#352600}
.call-button{background:#4d83d8;color:white}
.video-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.call-video{width:100%;max-height:300px;background:#07111f;border-radius:12px;object-fit:cover}
#incomingCallPanel{border:2px solid #42e8bd}
@media(max-width:680px){.layout{grid-template-columns:1fr}#messages{height:43vh}.container{margin:5px;padding:8px}.video-grid{grid-template-columns:1fr}}
</style>
</head>
<body>
<header>🌍 CHAT PRO GLOBAL 12.0</header>
<div class="container">
  <div class="panel">
    <span id="profileGreeting">Салом, <b>{{ username }}</b>!</span>
    <span id="status"> ● Пайваст шуд</span>
    <button class="theme-button" id="themeButton" onclick="toggleTheme()">☀️ Реҷаи равшан</button>
    <button class="notify-button" id="notifyButton" onclick="enableNotifications()">🔔 Фаъол кардани огоҳиномаҳо</button>
    <span id="unreadBadge" class="small">Огоҳии нав: 0</span>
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
      <div id="groupManagePanel" class="panel group-manage" style="display:none">
        <h3>⚙️ Идоракунии гурӯҳ</h3>
        <div id="groupRoleText" class="small"></div>
        <h4>Аъзоён</h4>
        <div id="groupMemberList"></div>
        <hr>
        <h4>Илова кардани дӯст</h4>
        <select id="groupAddMember"></select>
        <button onclick="addGroupMember()">➕ Илова ба гурӯҳ</button>
        <hr>
        <h4>Пайванди даъват</h4>
        <button onclick="createGroupInvite()">🔗 Сохтани пайванд</button>
        <button class="remove-button" onclick="revokeGroupInvites()">Бекор кардани пайванд</button>
        <div class="invite-row">
          <input id="groupInviteLink" readonly placeholder="Пайванди даъват дар ин ҷо пайдо мешавад">
          <button onclick="copyGroupInvite()">Нусха</button>
        </div>
        <div class="small">Пайвандро танҳо бо шахсони боваринок мубодила кун. Ҳар касе, ки онро дорад, метавонад ба гурӯҳ ҳамроҳ шавад.</div>
      </div>
      <div id="callControls" style="display:none;margin:8px 0">
        <button class="call-button" onclick="startCall('audio')">📞 Занги овозӣ</button>
        <button class="call-button" onclick="startCall('video')">🎥 Занги видеоӣ</button>
      </div>
      <div id="incomingCallPanel" class="panel" style="display:none">
        <b id="incomingCallText">Занги воридотӣ</b><br>
        <button onclick="acceptIncomingCall()">✅ Қабул кардан</button>
        <button class="stop-button" onclick="rejectIncomingCall()">❌ Рад кардан</button>
      </div>
      <div id="callPanel" class="panel" style="display:none">
        <b id="callStatus">Занг...</b>
        <div class="video-grid">
          <video id="remoteVideo" class="call-video" autoplay playsinline style="display:none"></video>
          <video id="localVideo" class="call-video" autoplay muted playsinline style="display:none"></video>
        </div>
        <audio id="remoteAudio" autoplay style="display:none"></audio>
        <button class="stop-button" onclick="endCall()">📴 Анҷом додани занг</button>
      </div>
      <div id="notice"></div>
      <input id="messageSearch" placeholder="🔎 Ҷустуҷӯ дар паёмҳои ин чат..." oninput="filterMessages()">
      <div class="small">Паёмҳои худро таҳрир ё нест карда метавонӣ.</div>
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
let unreadNotifications=0;

// WebRTC call state
let peerConnection=null;
let callStream=null;
let currentCallId=null;
let currentCallPeer=null;
let currentCallType=null;
let pendingIncomingCall=null;
let pendingIceCandidates=[];
let pendingLocalCandidates=[];
let callNegotiationReady=false;

function say(text){document.getElementById("notice").textContent=text;}

function applyTheme(theme){
  document.body.dataset.theme=theme;
  const button=document.getElementById("themeButton");
  if(button)button.textContent=theme==="light"?"🌙 Реҷаи торик":"☀️ Реҷаи равшан";
}

function toggleTheme(){
  const next=document.body.dataset.theme==="light"?"dark":"light";
  applyTheme(next);
  try{localStorage.setItem("chat_pro_theme",next);}catch(e){}
}

function enableNotifications(){
  const button=document.getElementById("notifyButton");
  if(!("Notification" in window)){
    say("Ин браузер огоҳиномаҳои компютериро дастгирӣ намекунад.");
    return;
  }
  if(Notification.permission==="granted"){
    button.textContent="✅ Огоҳиномаҳо фаъоланд";
    say("Огоҳиномаҳо аллакай фаъоланд.");
    return;
  }
  if(Notification.permission==="denied"){
    say("Огоҳиномаҳо дар танзимоти браузер манъ шудаанд. Барои сайт Allow интихоб кун.");
    return;
  }
  Notification.requestPermission().then(permission=>{
    if(permission==="granted"){
      button.textContent="✅ Огоҳиномаҳо фаъоланд";
      say("Огоҳиномаҳо фаъол шуданд!");
    }else{
      say("Иҷозати огоҳинома дода нашуд.");
    }
  }).catch(()=>say("Огоҳиномаҳо фаъол карда нашуданд."));
}

function notifyNewMessage(title,body){
  unreadNotifications++;
  document.getElementById("unreadBadge").textContent="Огоҳии нав: "+unreadNotifications;
  document.title="("+unreadNotifications+") CHAT PRO GLOBAL 12.0";
  if("Notification" in window && Notification.permission==="granted" && document.hidden){
    try{new Notification(title,{body:body,tag:"chat-pro-message"});}catch(e){}
  }
}

function clearNotificationCount(){
  unreadNotifications=0;
  const badge=document.getElementById("unreadBadge");
  if(badge)badge.textContent="Огоҳии нав: 0";
  document.title="CHAT PRO GLOBAL 12.0";
}

try{applyTheme(localStorage.getItem("chat_pro_theme")||"dark");}
catch(e){applyTheme("dark");}

window.addEventListener("focus",clearNotificationCount);
document.addEventListener("visibilitychange",()=>{
  if(!document.hidden)clearNotificationCount();
});

function addMessage(m){
  const box=document.getElementById("messages");
  const div=document.createElement("div");
  const messageType=selectedType;
  const chatId=selected;
  div.className="msg"+(m.sender===me?" mine":"");
  if(m.id!==undefined&&m.id!==null)div.dataset.messageId=String(m.id);
  div.dataset.chatType=messageType;
  const name=document.createElement("b");
  name.textContent=m.sender+": ";
  div.appendChild(name);
  if(m.message){const body=document.createElement("span");body.className="message-text";body.textContent=m.message;div.appendChild(body);}
  if(m.media_url){
    let media=null;
    if(m.media_type==="image"){media=document.createElement("img");media.alt="Сурат";}
    if(m.media_type==="video"){media=document.createElement("video");media.controls=true;}
    if(m.media_type==="audio"){media=document.createElement("audio");media.controls=true;media.preload="none";}
    if(media){media.src=m.media_url;media.className="media";div.appendChild(media);}
  }
  const time=document.createElement("div");time.className="small";time.textContent=m.created_at||"";div.appendChild(time);
  if(m.sender===me&&m.id!==undefined&&m.id!==null){
    const actions=document.createElement("div");actions.className="msg-actions";
    if(!m.media_url&&!m.media_type){
      const edit=document.createElement("button");edit.className="edit-button";edit.textContent="✏️ Таҳрир";
      edit.onclick=()=>editMessage(m.id,messageType,chatId);
      actions.appendChild(edit);
    }
    const del=document.createElement("button");del.className="delete-button";del.textContent="🗑 Нест кардан";
    del.onclick=()=>deleteMessage(m.id,messageType,chatId);
    actions.appendChild(del);div.appendChild(actions);
  }
  box.appendChild(div);box.scrollTop=box.scrollHeight;
  filterMessages();
}

function filterMessages(){
  const input=document.getElementById("messageSearch");
  const query=input?input.value.trim().toLowerCase():"";
  document.querySelectorAll("#messages .msg").forEach(node=>{
    node.style.display=!query||node.textContent.toLowerCase().includes(query)?"":"none";
  });
}

function findMessageNode(type,id){
  return Array.from(document.querySelectorAll("#messages .msg")).find(node=>
    node.dataset.chatType===type&&node.dataset.messageId===String(id)
  );
}

async function editMessage(id,type,chatId){
  const node=findMessageNode(type,id);
  const current=node?((node.querySelector(".message-text")||{}).textContent||""):"";
  const updated=prompt("Матни нави паёмро навис:",current);
  if(updated===null)return;
  if(!updated.trim()){say("Матни паём холӣ буда наметавонад.");return;}
  let url=type==="private"?"/api/messages/"+id:"/api/groups/messages/"+id;
  try{
    const res=await fetch(url,{method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify({message:updated.trim()})});
    const data=await res.json();
    if(!res.ok){say(data.error||"Паём таҳрир нашуд.");return;}
    say("Паём таҳрир шуд! ✅");
  }catch(e){say("Хатои пайвастшавӣ ҳангоми таҳрир.");}
}

async function deleteMessage(id,type,chatId){
  if(!confirm("Ин паёмро нест мекунӣ?"))return;
  let url=type==="private"?"/api/messages/"+id:"/api/groups/messages/"+id;
  try{
    const res=await fetch(url,{method:"DELETE"});
    const data=await res.json();
    if(!res.ok){say(data.error||"Паём нест нашуд.");return;}
    say("Паём нест карда шуд.");
  }catch(e){say("Хатои пайвастшавӣ ҳангоми несткунӣ.");}
}

function updateMessageNode(type,id,message){
  const node=findMessageNode(type,id);
  if(!node)return;
  const body=node.querySelector(".message-text");
  if(body)body.textContent=message;
  else{
    const name=node.querySelector("b");
    const span=document.createElement("span");span.className="message-text";span.textContent=message;
    if(name)name.after(span);else node.prepend(span);
  }
}

function removeMessageNode(type,id){
  const node=findMessageNode(type,id);
  if(node)node.remove();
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

async function loadGroupManagement(groupId){
  const panel=document.getElementById("groupManagePanel");
  const list=document.getElementById("groupMemberList");
  const select=document.getElementById("groupAddMember");
  const link=document.getElementById("groupInviteLink");
  list.replaceChildren();select.replaceChildren();link.value="";
  const res=await fetch("/api/groups/"+groupId+"/manage");
  const data=await res.json();
  if(!res.ok){panel.style.display="none";say(data.error||"Идоракунии гурӯҳ кушода нашуд.");return;}
  panel.style.display="block";
  document.getElementById("groupRoleText").textContent=
    data.my_role==="admin"?"Ту администратори ин гурӯҳ ҳастӣ.":"Ту узви гурӯҳ ҳастӣ.";

  data.members.forEach(member=>{
    const row=document.createElement("div");row.className="member-row";
    const label=document.createElement("span");
    label.textContent=member.username+(member.username===data.owner?" (соҳиб)":"")+
      (member.role==="admin"?" — администратор":" — аъзо");
    row.appendChild(label);
    const actions=document.createElement("div");actions.className="member-actions";
    if(data.my_role==="admin"&&member.username!==data.owner&&member.username!==me){
      if(data.is_owner){
        const roleButton=document.createElement("button");roleButton.className="admin-button";
        roleButton.textContent=member.role==="admin"?"Гирифтани админ":"Админ кардан";
        roleButton.onclick=()=>changeGroupRole(groupId,member.username,member.role==="admin"?"member":"admin");
        actions.appendChild(roleButton);
      }
      if(data.is_owner||member.role==="member"){
        const remove=document.createElement("button");remove.className="remove-button";
        remove.textContent="Хориҷ кардан";
        remove.onclick=()=>removeGroupMember(groupId,member.username);
        actions.appendChild(remove);
      }
    }
    row.appendChild(actions);list.appendChild(row);
  });

  if(data.my_role==="admin"){
    data.friends_not_in_group.forEach(username=>{
      const option=document.createElement("option");option.value=username;option.textContent=username;select.appendChild(option);
    });
    document.getElementById("groupRoleText").textContent+=
      " Метавонӣ дӯст илова кунӣ ва пайванди даъват созӣ.";
  }else{
    select.disabled=true;
  }
  document.getElementById("groupAddMember").disabled=data.my_role!=="admin";
}

async function addGroupMember(){
  if(selectedType!=="group")return;
  const username=document.getElementById("groupAddMember").value;
  if(!username){say("Аввал дӯст интихоб кун.");return;}
  const res=await fetch("/api/groups/"+selected+"/members",{
    method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({username})
  });
  const data=await res.json();
  if(!res.ok){say(data.error||"Илова нашуд.");return;}
  say("Дӯст ба гурӯҳ илова шуд!");
  await loadGroupManagement(selected);await loadGroups();
}

async function removeGroupMember(groupId,username){
  if(!confirm(""+username+"-ро аз гурӯҳ хориҷ мекунӣ?"))return;
  const res=await fetch("/api/groups/"+groupId+"/members/"+encodeURIComponent(username),{method:"DELETE"});
  const data=await res.json();
  if(!res.ok){say(data.error||"Аъзо хориҷ нашуд.");return;}
  say("Аъзо аз гурӯҳ хориҷ шуд.");
  await loadGroupManagement(groupId);await loadGroups();
}

async function changeGroupRole(groupId,username,role){
  const res=await fetch("/api/groups/"+groupId+"/role",{
    method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({username,role})
  });
  const data=await res.json();
  if(!res.ok){say(data.error||"Вазифа тағйир дода нашуд.");return;}
  say("Вазифаи аъзо тағйир ёфт.");
  await loadGroupManagement(groupId);
}

async function createGroupInvite(){
  if(selectedType!=="group")return;
  const res=await fetch("/api/groups/"+selected+"/invite",{method:"POST"});
  const data=await res.json();
  if(!res.ok){say(data.error||"Пайванд сохта нашуд.");return;}
  document.getElementById("groupInviteLink").value=data.link;
  say("Пайванди даъват сохта шуд. Онро нусха карда фирист.");
}

async function revokeGroupInvites(){
  if(selectedType!=="group")return;
  const res=await fetch("/api/groups/"+selected+"/invite",{method:"DELETE"});
  const data=await res.json();
  if(!res.ok){say(data.error||"Пайванд бекор нашуд.");return;}
  document.getElementById("groupInviteLink").value="";
  say("Пайвандҳои даъват бекор карда шуданд.");
}

async function copyGroupInvite(){
  const input=document.getElementById("groupInviteLink");
  if(!input.value){say("Аввал пайванд соз.");return;}
  input.select();input.setSelectionRange(0,99999);
  try{
    await navigator.clipboard.writeText(input.value);
    say("Пайванд нусха шуд!");
  }catch(e){say("Пайванд интихоб шуд. Ctrl+C пахш кун.");}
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
  document.getElementById("groupManagePanel").style.display="none";
  document.getElementById("callControls").style.display="block";
  document.getElementById("chatTitle").textContent="Чати хусусӣ бо "+username;
  document.getElementById("messages").replaceChildren();
  document.getElementById("messageSearch").value="";
  const res=await fetch("/api/history/"+encodeURIComponent(username));const data=await res.json();
  if(data.error){say(data.error);return;}data.forEach(addMessage);say("");
}

async function openGroup(groupId,groupName){
  selectedType="group";selected=groupId;
  document.getElementById("groupManagePanel").style.display="block";
  document.getElementById("callControls").style.display="none";
  socket.emit("join_group",{group_id:groupId});
  document.getElementById("chatTitle").textContent="👥 Гурӯҳ: "+groupName;
  document.getElementById("messages").replaceChildren();
  document.getElementById("messageSearch").value="";
  const res=await fetch("/api/groups/"+groupId+"/history");const data=await res.json();
  if(data.error){say(data.error);return;}data.forEach(addMessage);say("");
  await loadGroupManagement(groupId);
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

function createCallId(){
  if(window.crypto&&crypto.randomUUID)return crypto.randomUUID();
  return String(Date.now())+"_"+Math.random().toString(36).slice(2);
}

function callStatus(text){
  const node=document.getElementById("callStatus");
  if(node)node.textContent=text;
}

function showCallPanel(type,status){
  document.getElementById("callPanel").style.display="block";
  document.getElementById("remoteVideo").style.display=type==="video"?"block":"none";
  document.getElementById("localVideo").style.display=type==="video"?"block":"none";
  document.getElementById("remoteAudio").style.display=type==="audio"?"block":"none";
  callStatus(status);
}

function createPeerConnection(){
  const pc=new RTCPeerConnection({
    iceServers:[
      {urls:"stun:stun.l.google.com:19302"},
      {urls:"stun:stun1.l.google.com:19302"}
    ]
  });

  pc.onicecandidate=event=>{
    if(event.candidate&&currentCallPeer&&currentCallId){
      const payload={
        target:currentCallPeer,
        call_id:currentCallId,
        candidate:event.candidate.toJSON()
      };
      if(callNegotiationReady)socket.emit("ice_candidate",payload);
      else pendingLocalCandidates.push(payload);
    }
  };

  pc.ontrack=event=>{
    const stream=event.streams&&event.streams[0]
      ?event.streams[0]:new MediaStream([event.track]);
    if(currentCallType==="video"){
      const video=document.getElementById("remoteVideo");
      video.srcObject=stream;
      video.play().catch(()=>{});
    }else{
      const audio=document.getElementById("remoteAudio");
      audio.srcObject=stream;
      audio.play().catch(()=>{});
    }
  };

  pc.onconnectionstatechange=()=>{
    if(!pc||pc!==peerConnection)return;
    if(pc.connectionState==="connected")callStatus("✅ Занг пайваст шуд");
    else if(pc.connectionState==="connecting")callStatus("Пайваст шуда истодааст...");
    else if(pc.connectionState==="disconnected")callStatus("Пайвастшавӣ қатъ шуд...");
    else if(pc.connectionState==="failed")callStatus("Пайвастшавӣ нашуд. Шояд TURN лозим бошад.");
  };
  return pc;
}

async function addLocalTracks(type){
  if(!navigator.mediaDevices||!navigator.mediaDevices.getUserMedia){
    throw new Error("Микрофон ва камера танҳо дар HTTPS ё localhost дастрасанд.");
  }
  const constraints={audio:true,video:type==="video"?{width:{ideal:640},height:{ideal:480}}:false};
  callStream=await navigator.mediaDevices.getUserMedia(constraints);
  callStream.getTracks().forEach(track=>peerConnection.addTrack(track,callStream));
  if(type==="video"){
    const local=document.getElementById("localVideo");
    local.srcObject=callStream;
    local.play().catch(()=>{});
  }
}

async function flushIceCandidates(){
  if(!peerConnection||!peerConnection.remoteDescription)return;
  const waiting=pendingIceCandidates.splice(0);
  for(const candidate of waiting){
    try{await peerConnection.addIceCandidate(new RTCIceCandidate(candidate));}
    catch(error){console.warn("ICE candidate:",error);}
  }
}

function flushLocalCandidates(){
  callNegotiationReady=true;
  const waiting=pendingLocalCandidates.splice(0);
  waiting.forEach(payload=>socket.emit("ice_candidate",payload));
}

async function startCall(type){
  if(selectedType!=="private"||!selected){say("Барои занг аввал як дӯст интихоб кун.");return;}
  if(!window.isSecureContext){say("Барои занг микрофон ва камера localhost ё HTTPS талаб мекунанд.");return;}
  if(currentCallId){say("Шумо аллакай дар занг ҳастед.");return;}
  if(!window.RTCPeerConnection){say("Ин браузер WebRTC-ро дастгирӣ намекунад.");return;}

  currentCallId=createCallId();
  currentCallPeer=selected;
  currentCallType=type;
  pendingIceCandidates=[];
  pendingLocalCandidates=[];
  callNegotiationReady=false;
  showCallPanel(type,"Иҷозати микрофон ва камераро диҳ...");

  try{
    peerConnection=createPeerConnection();
    await addLocalTracks(type);
    const offer=await peerConnection.createOffer();
    await peerConnection.setLocalDescription(offer);
    socket.emit("call_offer",{
      target:currentCallPeer,
      call_id:currentCallId,
      call_type:type,
      offer:peerConnection.localDescription
    });
    callStatus("Занг фиристода шуд. Ҷавобро интизор шав...");
  }catch(error){
    say("Занг оғоз нашуд: "+error.message);
    socket.emit("call_end",{target:currentCallPeer,call_id:currentCallId});
    cleanupCall();
  }
}

async function acceptIncomingCall(){
  if(!pendingIncomingCall)return;
  const data=pendingIncomingCall;
  pendingIncomingCall=null;
  document.getElementById("incomingCallPanel").style.display="none";
  if(!window.isSecureContext){say("Барои занг localhost ё HTTPS лозим аст.");socket.emit("call_reject",{target:data.caller,call_id:data.call_id});cleanupCall();return;}

  try{
    currentCallId=data.call_id;
    currentCallPeer=data.caller;
    currentCallType=data.call_type;
    pendingLocalCandidates=[];
    callNegotiationReady=true;
    showCallPanel(currentCallType,"Занг қабул шуд. Пайваст мешавем...");
    peerConnection=createPeerConnection();
    await addLocalTracks(currentCallType);
    await peerConnection.setRemoteDescription(new RTCSessionDescription(data.offer));
    await flushIceCandidates();
    const answer=await peerConnection.createAnswer();
    await peerConnection.setLocalDescription(answer);
    socket.emit("call_answer",{
      target:currentCallPeer,
      call_id:currentCallId,
      answer:peerConnection.localDescription
    });
    callStatus("Ҷавоб фиристода шуд. Пайваст мешавем...");
  }catch(error){
    say("Занг қабул нашуд: "+error.message);
    socket.emit("call_reject",{target:currentCallPeer,call_id:currentCallId});
    cleanupCall();
  }
}

function rejectIncomingCall(){
  if(pendingIncomingCall){
    socket.emit("call_reject",{
      target:pendingIncomingCall.caller,
      call_id:pendingIncomingCall.call_id
    });
  }
  pendingIncomingCall=null;
  document.getElementById("incomingCallPanel").style.display="none";
  cleanupCall();
}

function endCall(){
  if(currentCallPeer&&currentCallId){
    socket.emit("call_end",{target:currentCallPeer,call_id:currentCallId});
  }
  cleanupCall();
}

function cleanupCall(){
  if(peerConnection){
    peerConnection.ontrack=null;
    peerConnection.onicecandidate=null;
    peerConnection.close();
    peerConnection=null;
  }
  if(callStream){
    callStream.getTracks().forEach(track=>track.stop());
    callStream=null;
  }
  const remoteVideo=document.getElementById("remoteVideo");
  const localVideo=document.getElementById("localVideo");
  const remoteAudio=document.getElementById("remoteAudio");
  remoteVideo.srcObject=null;
  localVideo.srcObject=null;
  remoteAudio.srcObject=null;
  document.getElementById("callPanel").style.display="none";
  document.getElementById("incomingCallPanel").style.display="none";
  pendingIncomingCall=null;
  pendingIceCandidates=[];
  pendingLocalCandidates=[];
  callNegotiationReady=false;
  currentCallId=null;
  currentCallPeer=null;
  currentCallType=null;
}

socket.on("incoming_call",data=>{
  if(currentCallId&&currentCallId!==data.call_id){
    socket.emit("call_reject",{target:data.caller,call_id:data.call_id});
    return;
  }
  pendingIncomingCall=data;
  pendingIceCandidates=[];
  pendingLocalCandidates=[];
  callNegotiationReady=false;
  currentCallId=data.call_id;
  currentCallPeer=data.caller;
  currentCallType=data.call_type;
  document.getElementById("incomingCallPanel").style.display="block";
  document.getElementById("incomingCallText").textContent=
    (data.call_type==="video"?"🎥 Занги видеоӣ аз ":"📞 Занги овозӣ аз ")+data.caller;
  say("Занги воридотӣ...");
});

socket.on("call_ringing",data=>{
  if(data.call_id===currentCallId){
    flushLocalCandidates();
    callStatus("Занг садо медиҳад. Ҷавобро интизор шав...");
  }
});

socket.on("call_answer",async data=>{
  if(!peerConnection||data.call_id!==currentCallId)return;
  try{
    await peerConnection.setRemoteDescription(new RTCSessionDescription(data.answer));
    await flushIceCandidates();
    callStatus("Ҷавоб қабул шуд. Пайваст мешавем...");
  }catch(error){say("Ҷавоби занг қабул нашуд: "+error.message);endCall();}
});

socket.on("ice_candidate",async data=>{
  if(data.call_id!==currentCallId)return;
  if(peerConnection&&peerConnection.remoteDescription){
    try{await peerConnection.addIceCandidate(new RTCIceCandidate(data.candidate));}
    catch(error){console.warn("ICE candidate:",error);}
  }else{
    pendingIceCandidates.push(data.candidate);
  }
});

socket.on("call_rejected",data=>{
  if(data.call_id!==currentCallId)return;
  say(data.message||"Занг рад карда шуд.");
  cleanupCall();
});

socket.on("call_ended",data=>{
  if(data.call_id!==currentCallId)return;
  say("Занг ба анҷом расид.");
  cleanupCall();
});

socket.on("call_error",data=>{
  say(data.message||"Хатои занг.");
  cleanupCall();
});

socket.on("private_message",m=>{
  const belongs=selectedType==="private"&&((m.sender===me&&m.recipient===selected)||(m.sender===selected&&m.recipient===me));
  if(belongs)addMessage(m);
  if(m.recipient===me&&m.sender!==me){
    const preview=m.message|| (m.media_type==="audio"?"Паёми овозӣ":m.media_type==="image"?"Сурат фиристод":m.media_type==="video"?"Видео фиристод":"Файли нав");
    if(!belongs||document.hidden){say("🔔 Паёми нав аз "+m.sender);notifyNewMessage("Паёми нав аз "+m.sender,preview);}
  }
});
socket.on("group_message",m=>{
  const belongs=selectedType==="group"&&Number(selected)===Number(m.group_id);
  if(belongs)addMessage(m);
  if(m.sender!==me&&(!belongs||document.hidden)){
    const preview=m.message|| (m.media_type==="audio"?"Паёми овозӣ фиристод":"Файли нав фиристод");
    say("🔔 Паёми нав дар гурӯҳи "+m.group_name);
    notifyNewMessage("Паём дар гурӯҳи "+m.group_name,m.sender+": "+preview);
  }
});
socket.on("group_invite",d=>{
  socket.emit("join_group",{group_id:d.group_id});loadGroups();
  say("Туро ба гурӯҳи "+d.name+" илова карданд!");
  notifyNewMessage("Даъват ба гурӯҳ","Туро ба гурӯҳи "+d.name+" илова карданд.");
});
socket.on("group_member_removed",d=>{
  loadGroups();
  if(selectedType==="group"&&Number(selected)===Number(d.group_id)){
    selectedType="";selected="";
    document.getElementById("groupManagePanel").style.display="none";
    document.getElementById("messages").replaceChildren();
    document.getElementById("chatTitle").textContent="Ту аз ин гурӯҳ хориҷ карда шудӣ.";
    say("Дастрасӣ ба гурӯҳ бекор шуд.");
  }
});
socket.on("message_changed",d=>{
  if(d.chat_type==="private"&&selectedType==="private")updateMessageNode("private",d.id,d.message);
});
socket.on("message_removed",d=>{
  if(d.chat_type==="private"&&selectedType==="private")removeMessageNode("private",d.id);
});
socket.on("group_message_changed",d=>{
  if(selectedType==="group"&&Number(selected)===Number(d.group_id))updateMessageNode("group",d.id,d.message);
});
socket.on("group_message_removed",d=>{
  if(selectedType==="group"&&Number(selected)===Number(d.group_id))removeMessageNode("group",d.id);
});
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
                pending_invite = session.pop("pending_group_invite", None)
                if pending_invite:
                    return redirect(url_for("join_group_invite", token=pending_invite))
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
            pending_invite = session.pop("pending_group_invite", None)
            if pending_invite:
                return redirect(url_for("join_group_invite", token=pending_invite))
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
    rows = con.execute("""SELECT id,sender,recipient,message,created_at,media_type,media_url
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
    cur = con.execute("""INSERT INTO messages(sender,recipient,message,created_at,media_type,media_url)
        VALUES(?,?,?,?,?,?)""", (logged_in(), recipient, caption, created, media_type, media_url))
    message_id = cur.lastrowid
    con.commit()
    con.close()
    payload = {"id": message_id, "sender": logged_in(), "recipient": recipient, "message": caption,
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
        cur = con.execute("""INSERT INTO messages(sender,recipient,message,created_at,media_type,media_url)
            VALUES(?,?, '', ?, 'audio', ?)""", (logged_in(), recipient, created, media_url))
        message_id = cur.lastrowid
        con.commit(); con.close()
        payload = {"id": message_id, "sender": logged_in(), "recipient": recipient, "message": "",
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
        cur = con.execute("""INSERT INTO group_messages(group_id,sender,message,created_at,media_type,media_url)
            VALUES(?,?, '', ?, 'audio', ?)""", (group_id, logged_in(), created, media_url))
        message_id = cur.lastrowid
        con.commit(); con.close()
        payload = {"id": message_id, "group_id": group_id, "group_name": group["name"], "sender": logged_in(),
                   "message": "", "created_at": created, "media_type": "audio", "media_url": media_url}
        socketio.emit("group_message", payload, to=group_room(group_id))
    else:
        con.close(); os.remove(os.path.join(MEDIA_FOLDER, filename))
        return jsonify({"error": "Навъи чат нодуруст аст."}), 400
    return jsonify({"ok": True, "message": "Овоз фиристода шуд!"})


@app.route("/api/messages/<int:message_id>", methods=["PATCH", "DELETE"])
def manage_private_message(message_id):
    username = logged_in()
    if not username:
        return jsonify({"error": "Аввал ворид шав."}), 401

    con = db()
    row = con.execute(
        "SELECT * FROM messages WHERE id=? AND sender=?",
        (message_id, username)
    ).fetchone()
    if not row:
        con.close()
        return jsonify({"error": "Паём ёфт нашуд ё он аз они ту нест."}), 404

    recipient = row["recipient"]
    if request.method == "PATCH":
        data = request.get_json(silent=True) or {}
        message = str(data.get("message", "")).strip()
        if not message or len(message) > 2000:
            con.close()
            return jsonify({"error": "Матни паём бояд аз 1 то 2000 аломат бошад."}), 400
        if row["media_url"] or row["media_type"]:
            con.close()
            return jsonify({"error": "Танҳо паёми матниро таҳрир кардан мумкин аст."}), 400
        con.execute("UPDATE messages SET message=? WHERE id=?", (message, message_id))
        con.commit()
        con.close()
        payload = {"id": message_id, "chat_type": "private", "message": message}
        socketio.emit("message_changed", payload, to=username)
        socketio.emit("message_changed", payload, to=recipient)
        return jsonify({"ok": True})

    media_url = row["media_url"] or ""
    con.execute("DELETE FROM messages WHERE id=?", (message_id,))
    con.commit()
    con.close()
    if media_url:
        filename = os.path.basename(media_url)
        filepath = os.path.join(MEDIA_FOLDER, filename)
        if os.path.isfile(filepath):
            try:
                os.remove(filepath)
            except OSError:
                pass
    payload = {"id": message_id, "chat_type": "private"}
    socketio.emit("message_removed", payload, to=username)
    socketio.emit("message_removed", payload, to=recipient)
    return jsonify({"ok": True})


@app.route("/api/groups/messages/<int:message_id>", methods=["PATCH", "DELETE"])
def manage_group_message(message_id):
    username = logged_in()
    if not username:
        return jsonify({"error": "Аввал ворид шав."}), 401

    con = db()
    row = con.execute(
        "SELECT * FROM group_messages WHERE id=? AND sender=?",
        (message_id, username)
    ).fetchone()
    if not row:
        con.close()
        return jsonify({"error": "Паём ёфт нашуд ё он аз они ту нест."}), 404

    group_id = row["group_id"]
    if not is_group_member(group_id, username, con):
        con.close()
        return jsonify({"error": "Ту узви ин гурӯҳ нестӣ."}), 403

    if request.method == "PATCH":
        data = request.get_json(silent=True) or {}
        message = str(data.get("message", "")).strip()
        if not message or len(message) > 2000:
            con.close()
            return jsonify({"error": "Матни паём бояд аз 1 то 2000 аломат бошад."}), 400
        if row["media_url"] or row["media_type"]:
            con.close()
            return jsonify({"error": "Танҳо паёми матниро таҳрир кардан мумкин аст."}), 400
        con.execute("UPDATE group_messages SET message=? WHERE id=?", (message, message_id))
        con.commit()
        con.close()
        payload = {"id": message_id, "chat_type": "group", "group_id": group_id, "message": message}
        socketio.emit("group_message_changed", payload, to=group_room(group_id))
        return jsonify({"ok": True})

    media_url = row["media_url"] or ""
    con.execute("DELETE FROM group_messages WHERE id=?", (message_id,))
    con.commit()
    con.close()
    if media_url:
        filename = os.path.basename(media_url)
        filepath = os.path.join(MEDIA_FOLDER, filename)
        if os.path.isfile(filepath):
            try:
                os.remove(filepath)
            except OSError:
                pass
    payload = {"id": message_id, "chat_type": "group", "group_id": group_id}
    socketio.emit("group_message_removed", payload, to=group_room(group_id))
    return jsonify({"ok": True})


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
        role = "admin" if member == logged_in() else "member"
        con.execute("INSERT INTO group_members(group_id,username,role) VALUES(?,?,?)",
                    (group_id, member, role))
    con.commit(); con.close()
    for member in members:
        socketio.emit("group_invite", {"group_id": group_id, "name": name}, to=member)
    return jsonify({"ok": True, "id": group_id, "name": name})


@app.route("/api/groups/<int:group_id>/manage")
def group_manage_info(group_id):
    username = logged_in()
    if not username:
        return jsonify({"error": "Аввал ворид шав."}), 401
    con = db()
    group = con.execute("SELECT id,name,owner FROM groups_chat WHERE id=?", (group_id,)).fetchone()
    if not group or not is_group_member(group_id, username, con):
        con.close()
        return jsonify({"error": "Гурӯҳ ёфт нашуд ё ту узви он нестӣ."}), 403
    my_role = group_role(group_id, username, con)
    members = con.execute(
        "SELECT username,role FROM group_members WHERE group_id=? ORDER BY CASE role WHEN 'admin' THEN 0 ELSE 1 END, username",
        (group_id,)
    ).fetchall()
    friends = con.execute(
        "SELECT friend FROM friends WHERE username=? ORDER BY friend", (username,)
    ).fetchall()
    current = {row["username"] for row in members}
    friends_not_in_group = [row["friend"] for row in friends if row["friend"] not in current]
    result = {
        "id": group_id,
        "name": group["name"],
        "owner": group["owner"],
        "my_role": my_role,
        "is_owner": group["owner"] == username,
        "members": [dict(row) for row in members],
        "friends_not_in_group": friends_not_in_group if my_role == "admin" else []
    }
    con.close()
    return jsonify(result)


@app.route("/api/groups/<int:group_id>/members", methods=["POST"])
def group_add_member(group_id):
    username = logged_in()
    if not username:
        return jsonify({"error": "Аввал ворид шав."}), 401
    data = request.get_json(silent=True) or {}
    target = str(data.get("username", "")).strip()
    con = db()
    group = con.execute("SELECT owner FROM groups_chat WHERE id=?", (group_id,)).fetchone()
    if not group or not is_group_admin(group_id, username, con):
        con.close()
        return jsonify({"error": "Танҳо администратор метавонад аъзо илова кунад."}), 403
    if not target or not are_friends(username, target, con):
        con.close()
        return jsonify({"error": "Танҳо дӯстони худро илова карда метавонӣ."}), 400
    if is_group_member(group_id, target, con):
        con.close()
        return jsonify({"error": "Ин корбар аллакай узви гурӯҳ аст."}), 400
    count = con.execute("SELECT COUNT(*) AS n FROM group_members WHERE group_id=?", (group_id,)).fetchone()["n"]
    if count >= 100:
        con.close()
        return jsonify({"error": "Дар ин гурӯҳ ҳадди аксар 100 аъзо мумкин аст."}), 400
    exists = con.execute("SELECT 1 FROM users WHERE username=?", (target,)).fetchone()
    if not exists:
        con.close()
        return jsonify({"error": "Корбар ёфт нашуд."}), 404
    con.execute("INSERT INTO group_members(group_id,username,role) VALUES(?,?,'member')", (group_id, target))
    name_row = con.execute("SELECT name FROM groups_chat WHERE id=?", (group_id,)).fetchone()
    con.commit()
    con.close()
    socketio.emit("group_invite", {"group_id": group_id, "name": name_row["name"]}, to=target)
    return jsonify({"ok": True})


@app.route("/api/groups/<int:group_id>/members/<path:target>", methods=["DELETE"])
def group_remove_member(group_id, target):
    username = logged_in()
    if not username:
        return jsonify({"error": "Аввал ворид шав."}), 401
    con = db()
    group = con.execute("SELECT owner FROM groups_chat WHERE id=?", (group_id,)).fetchone()
    if not group or not is_group_admin(group_id, username, con):
        con.close()
        return jsonify({"error": "Танҳо администратор метавонад аъзо хориҷ кунад."}), 403
    target_role = group_role(group_id, target, con)
    if not target_role:
        con.close()
        return jsonify({"error": "Аъзо ёфт нашуд."}), 404
    if target == group["owner"] or target == username:
        con.close()
        return jsonify({"error": "Соҳиби гурӯҳ ё худатро аз ин ҷо хориҷ карда намешавад."}), 400
    if target_role == "admin" and group["owner"] != username:
        con.close()
        return jsonify({"error": "Администратор танҳо аз ҷониби соҳиби гурӯҳ хориҷ карда мешавад."}), 403
    con.execute("DELETE FROM group_members WHERE group_id=? AND username=?", (group_id, target))
    con.commit()
    con.close()
    # Аъзои хориҷшуда дигар паёмҳои нави ҳуҷраи гурӯҳро намегирад.
    for sid, online_username in list(online.items()):
        if online_username == target:
            try:
                socketio.server.leave_room(sid, group_room(group_id), namespace="/")
            except Exception:
                pass
    socketio.emit("group_member_removed", {"group_id": group_id, "username": target}, to=target)
    return jsonify({"ok": True})


@app.route("/api/groups/<int:group_id>/role", methods=["POST"])
def group_change_role(group_id):
    username = logged_in()
    if not username:
        return jsonify({"error": "Аввал ворид шав."}), 401
    data = request.get_json(silent=True) or {}
    target = str(data.get("username", "")).strip()
    role = str(data.get("role", ""))
    if role not in ("admin", "member"):
        return jsonify({"error": "Вазифа нодуруст аст."}), 400
    con = db()
    group = con.execute("SELECT owner FROM groups_chat WHERE id=?", (group_id,)).fetchone()
    if not group or group["owner"] != username:
        con.close()
        return jsonify({"error": "Танҳо соҳиби гурӯҳ метавонад администратор таъин кунад."}), 403
    if target == group["owner"] or not is_group_member(group_id, target, con):
        con.close()
        return jsonify({"error": "Ин аъзо барои тағйири вазифа дастрас нест."}), 400
    con.execute("UPDATE group_members SET role=? WHERE group_id=? AND username=?", (role, group_id, target))
    con.commit()
    con.close()
    return jsonify({"ok": True})


@app.route("/api/groups/<int:group_id>/invite", methods=["POST", "DELETE"])
def group_invite_link(group_id):
    username = logged_in()
    if not username:
        return jsonify({"error": "Аввал ворид шав."}), 401
    con = db()
    if not is_group_admin(group_id, username, con):
        con.close()
        return jsonify({"error": "Танҳо администратор метавонад пайванд идора кунад."}), 403
    if request.method == "DELETE":
        con.execute("UPDATE group_invites SET active=0 WHERE group_id=?", (group_id,))
        con.commit()
        con.close()
        return jsonify({"ok": True})
    con.execute("UPDATE group_invites SET active=0 WHERE group_id=?", (group_id,))
    token = secrets.token_urlsafe(32)
    created = datetime.now().strftime("%Y-%m-%d %H:%M")
    con.execute("INSERT INTO group_invites(token,group_id,created_by,created_at,active) VALUES(?,?,?,?,1)",
                (token, group_id, username, created))
    con.commit()
    con.close()
    link = request.host_url.rstrip("/") + url_for("join_group_invite", token=token)
    return jsonify({"ok": True, "link": link})


@app.route("/join/<token>")
def join_group_invite(token):
    username = logged_in()
    if not username:
        session["pending_group_invite"] = token
        return redirect(url_for("login"))
    con = db()
    invite = con.execute(
        "SELECT group_id FROM group_invites WHERE token=? AND active=1", (token,)
    ).fetchone()
    if not invite:
        con.close()
        return "Пайванди даъват нодуруст ё бекор шудааст.", 404
    group_id = invite["group_id"]
    group = con.execute("SELECT name FROM groups_chat WHERE id=?", (group_id,)).fetchone()
    if not group:
        con.close()
        return "Гурӯҳ ёфт нашуд.", 404
    count = con.execute("SELECT COUNT(*) AS n FROM group_members WHERE group_id=?", (group_id,)).fetchone()["n"]
    if not is_group_member(group_id, username, con) and count >= 100:
        con.close()
        return "Гурӯҳ пур аст. Ҳадди аксар 100 аъзо.", 400
    con.execute("INSERT OR IGNORE INTO group_members(group_id,username,role) VALUES(?,?,'member')",
                (group_id, username))
    con.commit()
    con.close()
    return redirect(url_for("home") + "?joined_group=" + str(group_id))


@app.route("/api/groups/<int:group_id>/history")
def group_history(group_id):
    if not logged_in():
        return jsonify({"error": "Аввал ворид шав."}), 401
    con = db()
    if not is_group_member(group_id, logged_in(), con):
        con.close()
        return jsonify({"error": "Ту узви ин гурӯҳ нестӣ."}), 403
    rows = con.execute("""SELECT id,sender,message,created_at,media_type,media_url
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
    cur = con.execute("""INSERT INTO group_messages(group_id,sender,message,created_at,media_type,media_url)
        VALUES(?,?,?,?,'','')""", (group_id, sender, message, created))
    message_id = cur.lastrowid
    con.commit(); con.close()
    socketio.emit("group_message", {"id": message_id, "group_id": group_id, "group_name": group["name"],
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
    cur = con.execute("""INSERT INTO messages(sender,recipient,message,created_at,media_type,media_url)
        VALUES(?,?,?,?,'','')""", (sender, recipient, message, created))
    message_id = cur.lastrowid
    con.commit(); con.close()
    payload = {"id": message_id, "sender": sender, "recipient": recipient, "message": message,
               "created_at": created, "media_type": "", "media_url": ""}
    socketio.emit("private_message", payload, to=recipient)
    socketio.emit("private_message", payload, to=sender)


def clear_active_call(username, call_id=None):
    """Поксозии занги фаъол барои ҳар ду иштирокчӣ."""
    record = active_calls.get(username)
    if not record or (call_id and record.get("call_id") != call_id):
        return None
    peer = record.get("peer")
    active_calls.pop(username, None)
    other = active_calls.get(peer)
    if other and other.get("call_id") == record.get("call_id"):
        active_calls.pop(peer, None)
    return peer


@socketio.on("call_offer")
def call_offer_event(data):
    caller = logged_in()
    if not caller:
        return
    data = data or {}
    target = str(data.get("target", "")).strip()
    call_id = str(data.get("call_id", ""))[:80]
    call_type = data.get("call_type")
    offer = data.get("offer")

    if not target or target == caller or not call_id or call_type not in ("audio", "video") or not isinstance(offer, dict):
        emit("call_error", {"message": "Маълумоти занг нодуруст аст."})
        return

    con = db()
    friendship = are_friends(caller, target, con)
    exists = con.execute("SELECT 1 FROM users WHERE username=?", (target,)).fetchone()
    con.close()

    if not friendship or not exists:
        emit("call_error", {"message": "Барои занг аввал ин корбарро ба дӯстҳо илова кун."})
        return

    if target not in set(online.values()):
        emit("call_error", {"message": "Ин дӯст ҳоло онлайн нест."})
        return

    if caller in active_calls or target in active_calls:
        emit("call_error", {"message": "Ту ё дӯстат аллакай дар занги дигар ҳастед."})
        return

    active_calls[caller] = {"peer": target, "call_id": call_id}
    active_calls[target] = {"peer": caller, "call_id": call_id}

    socketio.emit("incoming_call", {
        "caller": caller,
        "call_id": call_id,
        "call_type": call_type,
        "offer": offer
    }, to=target)
    emit("call_ringing", {"call_id": call_id})


@socketio.on("call_answer")
def call_answer_event(data):
    username = logged_in()
    if not username:
        return
    data = data or {}
    target = str(data.get("target", "")).strip()
    call_id = str(data.get("call_id", ""))[:80]
    answer = data.get("answer")
    record = active_calls.get(username)
    if not record or record.get("peer") != target or record.get("call_id") != call_id or not isinstance(answer, dict):
        emit("call_error", {"message": "Ҷавоби занг эътибор надорад."})
        return
    socketio.emit("call_answer", {"call_id": call_id, "answer": answer}, to=target)


@socketio.on("ice_candidate")
def ice_candidate_event(data):
    username = logged_in()
    if not username:
        return
    data = data or {}
    target = str(data.get("target", "")).strip()
    call_id = str(data.get("call_id", ""))[:80]
    candidate = data.get("candidate")
    record = active_calls.get(username)
    if not record or record.get("peer") != target or record.get("call_id") != call_id:
        return
    if isinstance(candidate, dict):
        socketio.emit("ice_candidate", {"call_id": call_id, "candidate": candidate}, to=target)


@socketio.on("call_reject")
def call_reject_event(data):
    username = logged_in()
    if not username:
        return
    data = data or {}
    target = str(data.get("target", "")).strip()
    call_id = str(data.get("call_id", ""))[:80]
    record = active_calls.get(username)
    if not record or record.get("peer") != target or record.get("call_id") != call_id:
        return
    socketio.emit("call_rejected", {"call_id": call_id, "message": "Дӯстат зангро рад кард."}, to=target)
    clear_active_call(username, call_id)


@socketio.on("call_end")
def call_end_event(data):
    username = logged_in()
    if not username:
        return
    data = data or {}
    target = str(data.get("target", "")).strip()
    call_id = str(data.get("call_id", ""))[:80]
    record = active_calls.get(username)
    if not record or record.get("peer") != target or record.get("call_id") != call_id:
        return
    socketio.emit("call_ended", {"call_id": call_id}, to=target)
    clear_active_call(username, call_id)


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
    username = online.pop(request.sid, None)
    if username and username not in set(online.values()):
        record = active_calls.get(username)
        if record:
            peer = record.get("peer")
            call_id = record.get("call_id")
            if peer:
                socketio.emit("call_ended", {"call_id": call_id}, to=peer)
            clear_active_call(username, call_id)
    socketio.emit("online_update", sorted(set(online.values())))


@app.errorhandler(413)
def file_too_large(error):
    return jsonify({"error": "Файл аз ҳад калон аст. Андозаи иҷозатшуда 25 MB мебошад."}), 413


if __name__ == "__main__":
    print("CHAT PRO GLOBAL 12.0 STARTED!")
    print("Open: http://127.0.0.1:5000")
    socketio.run(app, host="0.0.0.0", port=5000, debug=False)
