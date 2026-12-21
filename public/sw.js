const version = 'krikbuzz-v3'
const shell = ['/','/style.css','/app.js','/icon.svg','/manifest.webmanifest']
self.addEventListener('install',e=>e.waitUntil(caches.open(version).then(c=>c.addAll(shell))))
self.addEventListener('activate',e=>e.waitUntil((async()=>{
  for (const key of await caches.keys()) {
    if (key.startsWith('krikbuzz-') && key!==version) await caches.delete(key)
  }
  await self.clients.claim()
})()))
self.addEventListener('fetch',e=>{
  const url = new URL(e.request.url)
  if (url.origin===location.origin && shell.includes(url.pathname)) {
    e.respondWith(fetch(e.request).catch(()=>caches.match(url.pathname)))
  }
})
