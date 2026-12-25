'use strict'
const $ = selector => document.querySelector(selector)
const base = '/api/matches/demo/'
const dialog = $('dialog')
const choices = [...document.querySelectorAll('.choices button')]
function readSaved(key) {
  try { return JSON.parse(localStorage.getItem(key)) } catch { return null }
}
const saved = readSaved('match')
const cache = Array.isArray(saved) && saved.length<=36 && saved.every((b,i)=>
  b?.type==='ball' && b.matchId==='demo' && Number.isSafeInteger(b.seq) && b.seq>0 &&
  b.seq===saved[0].seq-i && Number.isFinite(b.ts) && b.ts>0 && b.scores &&
  Number.isFinite(b.score?.runRate)) ? saved : []
let session = readSaved('session')
let cursor = cache[0]?.seq || 0
let windowKey, target, picked, toast, connected = false, chatId = 0

function fail(error) {
  $('#error').textContent = error.message
  clearTimeout(toast)
  toast = setTimeout(() => $('#error').textContent = '', 5500)
}

async function request(path, body) {
  const response = await fetch(path.startsWith('/') ? path : base + path, {
    method: body ? 'POST' : 'GET',
    headers: {'Content-Type':'application/json', Authorization:'Bearer '+(session?.token || '')},
    body: JSON.stringify(body)
  })
  const data = await response.json()
  if (response.status === 401) logout()
  if (!response.ok) throw Error(data.error || 'Request failed')
  if (path==='ask') {
    const seq = response.headers.get('X-Krikbuzz-Seq')
    const innings = Number(response.headers.get('X-Krikbuzz-Innings'))
    const team = response.headers.get('X-Krikbuzz-Team')
    if (seq && innings && team) data.context = team+' · '+inningsLabel(innings)+' · Delivery '+seq
  }
  return data
}

function node(tag, text, cls='') {
  const el = document.createElement(tag)
  el.className = cls
  el.textContent = text
  return el
}

function badge(b) {
  const el = node('span', b.event, 'badge')
  el.dataset.event = b.event
  el.setAttribute('role','img')
  el.setAttribute('aria-label', ({Wd:'Wide',Nb:'No ball',W:'Wicket',1:'1 run'})[b.event] || b.event+' runs')
  return el
}

function rows(selector, data, empty) {
  const list = $(selector)
  list.replaceChildren()
  for (const [label,value] of data) {
    const row = node('div',label,'row')
    row.append(node('b',value))
    list.append(row)
  }
  if (!data.length) list.textContent = empty
}

// Presentation only. Keep the monotonic innings ID in every request and pick key.
function inningsLabel(id) {
  return 'Cycle '+Math.ceil(id/2)+' · Innings '+(id%2 || 2)+'/2'
}

function setText(selector, text) {
  const el = $(selector)
  if (el.textContent!==text) el.textContent = text
}

function render() {
  const b = cache[0]
  if (!b) return
  setText('#innings', inningsLabel(b.innings))
  $('#teams').replaceChildren(b.team+' ',node('small','vs'),b.team==='India'?' Australia':' India')
  if ($('#score').dataset.seq!==String(b.seq)) {
    $('#score').dataset.seq = b.seq
    $('#score').replaceChildren(b.total+'/'+b.wickets,node('small',b.score.overs+' / 5 overs'))
  }
  $('#rate').textContent = 'CRR '+b.score.runRate.toFixed(2)+'   ·   Over '+b.over+'   ·   '+b.overRuns+' runs'
  $('#strip').replaceChildren(...cache.filter(x=>x.innings===b.innings && x.over===b.over).reverse().map(badge))
  const batting = Object.entries(b.scores)
  batting.push(['Extras', b.total - Object.values(b.scores).reduce((a,c)=>a+c,0)])
  rows('#batting',batting)
  $('#feed').replaceChildren(...cache.flatMap((x,index)=>{
    const row = node('div','','row')
    const ball = x.legal ? (x.legalBalls-1)%6+1 : x.legalBalls%6+1
    row.append(node('time',(x.over-1)+'.'+ball),badge(x),
      node('span',x.commentary || x.batter+' · '+x.event), node('b',x.total+'/'+x.wickets))
    row.title = inningsLabel(x.innings)+' · Delivery '+x.seq
    if (index && cache[index-1].innings !== x.innings) {
      return [node('h3',x.team+' · '+inningsLabel(x.innings)),row]
    }
    return [row]
  }))
  try { localStorage.match = JSON.stringify(cache) } catch { /* Live view still works. */ }
}

function paintPick() {
  setText('#pick', picked ? 'Your pick · '+picked+' runs' : '')
  for (const button of choices) {
    button.disabled = !!picked || !connected || !target
    button.setAttribute('aria-pressed',String(picked===button.textContent))
  }
}

async function updatePick(next) {
  const key = next.innings+'-'+next.over
  if (key===windowKey) return
  windowKey = key
  target = next
  picked = null
  $('#prompt').textContent = 'Runs in over '+next.over+'? · '+inningsLabel(next.innings)
  paintPick()
  if (session) {
    try {
      const mine = await request('predictions')
      if (windowKey===key) picked = mine.bucket
      paintPick()
    } catch(e) { fail(e) }
  }
}

for (const button of choices) button.onclick = async () => {
  if (!session) return dialog.showModal()
  const key = windowKey
  try {
    const result = await request('predictions',{...target,bucket:button.textContent})
    if (key===windowKey) picked = result.bucket
    paintPick()
  } catch(e) { fail(e) }
}

let replayDirty = false
function renderDelivery() {
  // Process every sequence, but paint the replay just once at the state boundary.
  if (connected) render()
  else replayDirty = true
}
function flushReplay() {
  if (replayDirty) render()
  replayDirty = false
}

function handle(msg, ws) {
  if (msg.type==='reset') {
    cursor = msg.since
    cache.length = 0
    try { localStorage.removeItem('match') } catch {}
    chatId = 0
    target = picked = windowKey = null
    latestQuestion++
    $('#messages').textContent = 'Start the conversation.'
    $('#answer').textContent = 'Try “run rate” or “last ball”.'
    $('#summary').hidden = true
    $('#innings').textContent = ''
    $('#teams').replaceChildren('India ',node('small','vs'),' Australia')
    delete $('#score').dataset.seq
    $('#score').textContent = '—'
    $('#strip').replaceChildren()
    for (const id of ['#rate','#feed','#batting']) $(id).textContent = 'Waiting for the first ball'
    setText('#connection','Refreshing scorecard…')
    paintPick()
  } else if (msg.type==='ball') {
    if (msg.seq<=cursor) return
    if (msg.seq!==cursor+1) return ws.close()
    cursor = msg.seq
    cache.unshift(msg)
    cache.splice(36)
    renderDelivery()
    if (msg.wicket && connected && !$('#alerts').hidden && localStorage.alerts==='yes') notify(msg).catch(fail)
  } else if (msg.type==='commentary') {
    const b = cache.find(x=>x.seq===msg.seq)
    if (b && b.commentary!==msg.text) { b.commentary = msg.text; renderDelivery() }
  } else if (msg.type==='state') {
    flushReplay()
    connected = true
    setText('#connection','● LIVE')
    updatePick(msg.nextOver)
    paintPick()
    rows('#leaders',msg.leaderboard.map((x,i)=>[(i+1)+'. '+x.name,x.points+' pts']),
      'Scores appear after predictions settle.')
    const s = msg.summary
    if (s) {
      $('#summary').hidden = false
      $('#summary').replaceChildren(node('h2',s.team+' · '+inningsLabel(s.innings)),
        ...s.highlights.map(x=>node('p',x)))
    }
  } else if (msg.type==='chat' && msg.id>chatId) {
    const log = $('#messages')
    if (!chatId) log.replaceChildren()
    chatId = msg.id
    const p = node('p','')
    p.append(node('b',msg.name+'  '),msg.text)
    log.append(p)
    if (log.children.length>60) log.firstChild.remove()
    log.scrollTop = log.scrollHeight
  }
}

async function connect() {
  if (!cursor) {
    try {
      const [state] = await request('/api/matches')
      cursor = Math.max(0,(state.lastBall.seq || 0)-36)
    } catch { /* the socket retries independently */ }
  }
  const ws = new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+
    '/ws?matchId=demo&since='+cursor+(cache.length ? '&sinceTs='+cache[0].ts : ''))
  ws.onmessage = e=>handle(JSON.parse(e.data),ws)
  ws.onclose = () => {
    flushReplay()
    connected = false
    windowKey = null
    paintPick()
    setText('#connection','Offline · retrying')
    setTimeout(connect,1500)
  }
}

for (const tab of document.querySelectorAll('nav button')) tab.onclick = () => {
  for (const el of tab.parentElement.children) {
    el.setAttribute('aria-pressed',String(el===tab))
    $('#'+el.dataset.view).hidden = el!==tab
  }
}

function account() {
  $('#account').textContent = session ? 'Sign out' : 'Sign in'
  windowKey = null
  if (target) updatePick(target)
}
function logout() {
  session = null
  localStorage.removeItem('session')
  account()
}
$('#account').onclick = async ()=>{
  if (!session) return dialog.showModal()
  try { await request('/api/auth/logout',{}) } catch(e) { fail(e) }
  logout()
}
$('#close').onclick = ()=>dialog.close()
const [email,password,username] = $('#auth').querySelectorAll('input')
function authMode(signup) {
  username.hidden = !signup
  username.required = signup
  password.autocomplete = signup?'new-password':'current-password'
  $('#auth h2').textContent = signup?'Create account':'Sign in'
  $('#switch').textContent = signup?'Sign in':'Create account'
  $('#auth div').textContent = ''
}
$('#switch').onclick = ()=>{
  authMode(username.hidden)
  email.focus()
}
dialog.onclose = ()=>{
  $('#auth').reset()
  authMode(false)
}
$('#auth').onsubmit = async e=>{
  e.preventDefault()
  try {
    session = await request('/api/auth/'+(username.hidden?'login':'signup'),
      {email:email.value,password:password.value,name:username.value})
    localStorage.session = JSON.stringify(session)
    account()
    dialog.close()
  } catch(error) { $('#auth div').textContent = error.message }
}
$('#chat').onsubmit = async e=>{
  e.preventDefault()
  if (!session) return dialog.showModal()
  try {
    await request('chat',{text:$('#chat input').value})
    e.target.reset()
  } catch(error) { fail(error) }
}
let latestQuestion = 0
$('#ask').onsubmit = async e=>{
  e.preventDefault()
  const id = ++latestQuestion
  $('#answer').textContent = 'Checking the scorecard…'
  try {
    const {answer,context} = await request('ask',{question:$('#ask input').value})
    if (id!==latestQuestion) return
    $('#answer').replaceChildren(answer)
    if (context) $('#answer').append(node('span',context,'snapshot'))
  } catch(error) {
    if (id===latestQuestion) $('#answer').textContent = error.message
  }
}
render()
account()
paintPick()
connect()

// The authenticated Codex preview may deny service worker script requests.
// Avoid registering there. On other origins registration is best effort.
const preview = location.hostname.endsWith('--preview.chatgpt.site')
const offlineNote = $('#offline-note')
if (preview) {
  offlineNote.textContent = 'Preview mode · A connection is required to reload this scorecard.'
} else if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').then(async ()=>{
    await navigator.serviceWorker.ready
    offlineNote.textContent = 'Latest scorecard available offline on this device.'
    if (!('Notification' in window)) return
    const alerts = $('#alerts')
    alerts.hidden = false
    function label() {
      alerts.textContent = localStorage.alerts==='yes' ? 'Alerts on' : 'Wicket alerts'
    }
    label()
    alerts.onclick = async ()=>{
      if (localStorage.alerts==='yes') localStorage.alerts = 'no'
      else if (await Notification.requestPermission()==='granted') localStorage.alerts = 'yes'
      else fail(Error('Notifications are disabled in this browser.'))
      label()
    }
  }).catch(()=>{
    offlineNote.textContent = 'Offline storage unavailable · Keep this page open for live updates.'
  })
}
async function notify(ball) {
  const reg = await navigator.serviceWorker.ready
  await reg.showNotification('Wicket! '+ball.batter+' is out', {
    body:ball.team+' '+ball.total+'/'+ball.wickets, icon:'/icon.svg',tag:'wicket-'+ball.seq
  })
}

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition
if (Recognition) {
  const voice = $('#voice')
  voice.hidden = false
  voice.onclick = ()=>{
    const mic = new Recognition()
    mic.lang = 'en-IN'
    mic.onresult = event=>{
      $('#ask input').value = event.results[0][0].transcript
      $('#ask').requestSubmit()
    }
    mic.onerror = ()=>fail(Error('Voice unavailable. Type your question instead.'))
    mic.onend = ()=>{ voice.disabled=false; voice.textContent='Voice' }
    mic.start()
    voice.disabled=true
    voice.textContent='Listening…'
  }
}
