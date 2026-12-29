const DB_NAME = 'agency-console-db';
const DB_VERSION = 2;

let dbPromise = null;

function openDb() {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains('threads')) {
        const threads = db.createObjectStore('threads', { keyPath: 'id' });
        threads.createIndex('updatedAt', 'updatedAt', { unique: false });
      }
      if (!db.objectStoreNames.contains('messages')) {
        const messages = db.createObjectStore('messages', { keyPath: 'id' });
        messages.createIndex('threadId', 'threadId', { unique: false });
      }
      if (!db.objectStoreNames.contains('kv')) {
        db.createObjectStore('kv', { keyPath: 'key' });
      }
      if (!db.objectStoreNames.contains('releases')) {
        db.createObjectStore('releases', { keyPath: 'release_id' });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  return dbPromise;
}

function txDone(tx) {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error || new Error('Transaction aborted'));
  });
}

export async function listThreads() {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction('threads', 'readonly');
    const req = tx.objectStore('threads').getAll();
    req.onsuccess = () => {
      const rows = req.result || [];
      rows.sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
      resolve(rows);
    };
    req.onerror = () => reject(req.error);
  });
}

export async function saveThread(thread) {
  const db = await openDb();
  const tx = db.transaction('threads', 'readwrite');
  tx.objectStore('threads').put(thread);
  await txDone(tx);
  return thread;
}

export async function deleteThread(threadId) {
  const db = await openDb();
  const tx = db.transaction(['threads', 'messages'], 'readwrite');
  tx.objectStore('threads').delete(threadId);

  const msgStore = tx.objectStore('messages');
  const idx = msgStore.index('threadId');
  const range = IDBKeyRange.only(threadId);
  idx.openCursor(range).onsuccess = (e) => {
    const cursor = e.target.result;
    if (cursor) {
      cursor.delete();
      cursor.continue();
    }
  };
  await txDone(tx);
}

export async function listMessages(threadId) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction('messages', 'readonly');
    const idx = tx.objectStore('messages').index('threadId');
    const req = idx.getAll(IDBKeyRange.only(threadId));
    req.onsuccess = () => {
      const rows = req.result || [];
      rows.sort((a, b) => (a.createdAt || 0) - (b.createdAt || 0));
      resolve(rows);
    };
    req.onerror = () => reject(req.error);
  });
}

export async function saveMessage(message) {
  const db = await openDb();
  const tx = db.transaction('messages', 'readwrite');
  tx.objectStore('messages').put(message);
  await txDone(tx);
  return message;
}

export async function saveCachedSnapshot(snapshot) {
  if (!snapshot?.release_id) return null;
  const db = await openDb();
  const tx = db.transaction('releases', 'readwrite');
  tx.objectStore('releases').put({ ...snapshot, cachedAt: Date.now() });
  await txDone(tx);
  return snapshot;
}

export async function getCachedSnapshot(releaseId) {
  if (!releaseId) return null;
  const db = await openDb();
  return new Promise((resolve) => {
    const tx = db.transaction('releases', 'readonly');
    const req = tx.objectStore('releases').get(releaseId);
    req.onsuccess = () => resolve(req.result || null);
    req.onerror = () => resolve(null);
  });
}

export async function pruneCachedSnapshots(validReleaseIds = []) {
  const valid = new Set(Array.from(validReleaseIds || [], (id) => String(id || '')).filter(Boolean));
  const db = await openDb();
  const tx = db.transaction('releases', 'readwrite');
  const store = tx.objectStore('releases');
  store.openCursor().onsuccess = (e) => {
    const cursor = e.target.result;
    if (!cursor) return;
    if (!valid.has(String(cursor.key || ''))) {
      cursor.delete();
    }
    cursor.continue();
  };
  await txDone(tx);
}

export async function kvGet(key, fallback = null) {
  const db = await openDb();
  return new Promise((resolve) => {
    const tx = db.transaction('kv', 'readonly');
    const req = tx.objectStore('kv').get(key);
    req.onsuccess = () => resolve(req.result ? req.result.value : fallback);
    req.onerror = () => resolve(fallback);
  });
}

export async function kvSet(key, value) {
  const db = await openDb();
  const tx = db.transaction('kv', 'readwrite');
  tx.objectStore('kv').put({ key, value, updatedAt: Date.now() });
  await txDone(tx);
}
