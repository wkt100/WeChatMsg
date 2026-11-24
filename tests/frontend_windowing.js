// 用 Node vm + 最小 DOM 桩运行页面脚本，验证窗口化渲染。需先启动演示服务（8766，含 wxid_big 会话）。
const fs = require('fs'), vm = require('vm'), path = require('path');
const BASE = 'http://127.0.0.1:8766';
const html = fs.readFileSync(path.join(__dirname, '..', 'memotrace', 'web', 'index.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];

function matches(n, sel) {
  return sel.split(',').some(s => {
    s = s.trim();
    if (s[0] === '.') return (n.className || '').split(' ').includes(s.slice(1));
    if (s.startsWith('[data-')) {
      const inner = s.slice(6, -1), eq = inner.indexOf('=');
      const key = eq < 0 ? inner : inner.slice(0, eq), val = eq < 0 ? null : inner.slice(eq + 2, -1);
      return n.dataset[key] !== undefined && (val === null || String(n.dataset[key]) === val);
    }
    return false;
  });
}
class N {
  constructor(tag) {
    this.tag = tag; this.kids = []; this.parent = null; this.dataset = {}; this.className = ''; this.id = '';
    this.style = {}; this.attrs = {}; this.scrollTop = 0; this.value = ''; this.textContent = ''; this.isFrag = false;
    this.classList = {
      add: c => { if (!this.className.split(' ').includes(c)) this.className = (this.className + ' ' + c).trim(); },
      remove: c => { this.className = this.className.split(' ').filter(x => x && x !== c).join(' '); },
      contains: c => this.className.split(' ').includes(c),
    };
  }
  get firstChild() { return this.kids[0] || null; }
  get lastChild() { return this.kids[this.kids.length - 1] || null; }
  get scrollHeight() { return this.kids.length * 40; }
  get clientHeight() { return 400; }
  remove() { if (this.parent) { const i = this.parent.kids.indexOf(this); if (i >= 0) this.parent.kids.splice(i, 1); this.parent = null; } }
  _ins(arr, at) {
    const list = [], ref = this.kids[at];
    for (const x of arr) { if (x.isFrag) { list.push(...x.kids); x.kids = []; } else list.push(x); }
    for (const x of list) x.remove();
    let idx = ref ? this.kids.indexOf(ref) : this.kids.length;
    if (idx < 0) idx = this.kids.length;
    for (const x of list) { x.parent = this; }
    this.kids.splice(idx, 0, ...list);
  }
  append(...a) { this._ins(a, this.kids.length); }
  prepend(...a) { this._ins(a, 0); }
  insertBefore(n, ref) { this._ins([n], this.kids.indexOf(ref)); }
  replaceChildren(...a) { this.kids.forEach(k => { k.parent = null; }); this.kids = []; this._ins(a, 0); }
  replaceWith(n) { const p = this.parent; if (!p) return; const i = p.kids.indexOf(this); p._ins([n], i); this.remove(); }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener() {} focus() {} blur() {} scrollIntoView() {}
  all(sel) { const out = []; const walk = n => { for (const k of n.kids) { if (matches(k, sel)) out.push(k); walk(k); } }; walk(this); return out; }
  querySelectorAll(sel) { return this.all(sel); }
  querySelector(sel) { return this.all(sel)[0] || null; }
  byId(id) { for (const k of this.kids) { if (k.id === id) return k; const r = k.byId(id); if (r) return r; } return null; }
}

const root = new N('root');
for (const m of html.split('<script>')[0].matchAll(/id="([a-z-]+)"/g)) {
  if (m[1] === 'empty') continue;
  const n = new N('div'); n.id = m[1]; root.append(n);
}
const scroller = root.byId('scroll');
const ctx = vm.createContext({
  document: {
    getElementById: id => root.byId(id), createElement: t => new N(t), createDocumentFragment: () => { const f = new N('#frag'); f.isFrag = true; return f; },
    documentElement: { dataset: {} }, addEventListener() {}, activeElement: { tagName: 'BODY' },
  },
  localStorage: { getItem: () => null, setItem() {} }, matchMedia: () => ({ matches: false }),
  fetch: u => fetch(BASE + u), setTimeout, clearTimeout, URL, navigator: { clipboard: {} },
});
vm.runInContext(script, ctx);
const ev = code => vm.runInContext(code, ctx);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const seqs = () => scroller.all('[data-seq]').map(n => Number(n.dataset.seq));
const contiguous = a => a.every((v, i) => i === 0 || v === a[i - 1] + 1);
let fails = 0, maxRows = 0;
function check(name, cond, extra) { if (!cond) fails++; console.log((cond ? 'PASS ' : 'FAIL ') + name + (extra ? ' | ' + extra : '')); }

(async () => {
  await sleep(600);
  check('sessions loaded', ev('sessions.length') >= 3, 'count=' + ev('sessions.length'));
  await ev('openConversation(sessions.find(s => s.username === "wxid_big"))');
  let s = seqs();
  check('open: newest 50', s.length === 50 && s[0] === 951 && s[49] === 1000, s[0] + '..' + s[s.length - 1]);
  for (let i = 0; i < 7; i++) { await ev('loadOlder()'); maxRows = Math.max(maxRows, seqs().length); }
  s = seqs();
  check('older x7: rows capped at 300', s.length === 300 && maxRows <= 350, 'rows=' + s.length + ' peak=' + maxRows);
  check('older x7: contiguous window', contiguous(s), s[0] + '..' + s[s.length - 1]);
  check('older x7: newer cursor = window bottom', ev('newer') === s[s.length - 1] && ev('cursor') === s[0], 'newer=' + ev('newer') + ' cursor=' + ev('cursor'));
  for (let i = 0; i < 8 && ev('newer') !== null; i++) await ev('loadNewer()');
  s = seqs();
  check('newer to end: capped, ends at 1000', s.length <= 300 && s[s.length - 1] === 1000 && ev('newer') === null, 'rows=' + s.length + ' ' + s[0] + '..' + s[s.length - 1]);
  check('newer to end: contiguous, cursor at window top', contiguous(s) && ev('cursor') === s[0], 'cursor=' + ev('cursor'));
  await ev('jumpTo(500)');
  s = seqs();
  check('jump 500: target present and last', s.includes(500) && s[s.length - 1] === 500, s[0] + '..' + s[s.length - 1]);
  await ev('loadNewer()');
  s = seqs();
  check('jump 500: can continue forward', s[s.length - 1] === 550 && contiguous(s), 'last=' + s[s.length - 1]);
  ev('locateOrigin(10)');
  await sleep(500);
  s = seqs();
  check('recycled origin: locateOrigin re-jumps', s.includes(10) && s[s.length - 1] === 10, s[0] + '..' + s[s.length - 1]);
  console.log(fails ? 'FAILED ' + fails : 'ALL PASSED');
  process.exit(fails ? 1 : 0);
})().catch(e => { console.log('ERROR ' + e.stack); process.exit(2); });
