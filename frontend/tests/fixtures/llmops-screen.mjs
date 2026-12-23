// 화면 컴포넌트를 DOM 없이 실행하는 작은 훅 런타임. 자식 컴포넌트는 실행하지 않고 요소로 남긴다.
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import ts from "typescript";

const require = createRequire(import.meta.url);
const frontend = new URL("../../", import.meta.url);

export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

const changed = (a, b) => !a || !b || a.length !== b.length || a.some((value, index) => !Object.is(value, b[index]));
const nodes = node => node == null || typeof node === "boolean" ? [] : Array.isArray(node) ? node.flatMap(nodes)
  : typeof node === "object" ? [node, ...nodes(node.props?.children)] : [node];
export const text = node => nodes(node).filter(item => typeof item === "string" || typeof item === "number").join("");
export const every = (node, predicate) => nodes(node).filter(item => typeof item === "object" && predicate(item));
export const within = (node, predicate) => every(node, predicate)[0];
// 훅이 없는 자식 컴포넌트만 이름을 골라 펼친다.
export const expand = (node, names) => Array.isArray(node) ? node.map(item => expand(item, names))
  : node && typeof node === "object" ? typeof node.type === "function" && names.includes(node.type.name) ? expand(node.type(node.props), names)
    : { ...node, props: { ...node.props, children: expand(node.props.children, names) } } : node;

// screen("app/admin/llmops/ops/page", { server, url }) — server(method, path, body) 가 가짜 API 다.
export function screen(file, { server = () => { throw new Error("no server"); }, url = "/admin/llmops", props = {}, component = "default", session = new Map() } = {}) {
  let slots = [], cursor = 0, dirty = false, tree = null;
  const pending = new Map();
  const hooks = {
    useState(initial) {
      const index = cursor++;
      const slot = slots[index] ??= { value: typeof initial === "function" ? initial() : initial };
      slot.set ??= next => {
        const value = typeof next === "function" ? next(slot.value) : next;
        if (!Object.is(value, slot.value)) { slot.value = value; dirty = true; }
      };
      return [slot.value, slot.set];
    },
    useRef(initial) { return slots[cursor++] ??= { current: initial }; },
    useMemo(make, deps) {
      const index = cursor++;
      if (!slots[index] || changed(slots[index].deps, deps)) slots[index] = { deps, value: make() };
      return slots[index].value;
    },
    useCallback(fn, deps) { return hooks.useMemo(() => fn, deps); },
    useEffect(run, deps) {
      const index = cursor++, old = slots[index];
      if (old && !changed(old.deps, deps)) return;
      const slot = slots[index] = { deps, cleanup: old?.cleanup };
      pending.set(index, () => { slot.cleanup?.(); const cleanup = run(); slot.cleanup = typeof cleanup === "function" ? cleanup : undefined; });
    },
    useContext: () => ({}),
    createContext: () => ({ Provider: "Provider" }),
    Suspense: "Suspense",
  };
  const jsx = (type, elementProps, key) => ({ type, props: elementProps ?? {}, key });

  let here = new URL(url, "http://test");
  let search = new URLSearchParams(here.search);
  // 같은 주소로 바꿔도 다시 읽는 일이 있었어서(P2-3) 늘 새 객체를 준다.
  const go = href => { here = new URL(href, here); search = new URLSearchParams(here.search); dirty = true; };
  const router = { replace: go, push: go };

  const listeners = new Set(), timers = new Map();
  let timer = 0;
  globalThis.window = {
    addEventListener: (type, fn) => { if (type === "keydown") listeners.add(fn); },
    removeEventListener: (type, fn) => listeners.delete(fn),
    setTimeout: fn => { timers.set(++timer, fn); return timer; },
    clearTimeout: id => timers.delete(id),
    confirm: () => true,
    matchMedia: () => ({ matches: false }),
  };
  globalThis.document = { activeElement: null };
  globalThis.localStorage = { getItem: () => null, setItem: () => {} };
  // 같은 session 을 넘기면 화면을 새로 만들어도 남는다.
  globalThis.sessionStorage = { getItem: key => session.get(key) ?? null, setItem: (key, value) => session.set(key, String(value)), removeItem: key => session.delete(key) };
  const calls = [];
  const request = async (method, path, body) => { calls.push({ method, path, body }); return server(method, path, body); };

  const mocks = {
    react: hooks,
    "react/jsx-runtime": { jsx, jsxs: jsx, Fragment: "Fragment" },
    "react-dom": { createPortal: children => children },
    "next/link": { __esModule: true, default: "a" },
    "next/navigation": { useSearchParams: () => search, usePathname: () => here.pathname, useRouter: () => router },
    "@/lib/api/client": { ApiError },
    "@/lib/member-auth-request": {},
    "@/lib/member-auth": { useMemberAuth: () => ({ status: "authenticated", user: { is_superuser: true } }) },
    "@/components/chat-answer": { ChatAnswer: "ChatAnswer" },
  };
  const cache = new Map();
  const load = path => {
    if (cache.has(path.href)) return cache.get(path.href);
    const code = ts.transpileModule(readFileSync(path, "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true } }).outputText;
    const loaded = { exports: {} };
    cache.set(path.href, loaded.exports);
    new Function("require", "module", "exports", code)(id => {
      if (id in mocks) return mocks[id];
      if (id.endsWith(".css")) return { __esModule: true, default: new Proxy({}, { get: (_, key) => String(key) }) };
      if (!id.startsWith(".") && !id.startsWith("@/")) return require(id);
      const base = id.startsWith("@/") ? new URL(id.slice(2), frontend) : new URL(id, path);
      const found = [".tsx", ".ts"].map(ext => new URL(base.href + ext)).find(candidate => existsSync(candidate));
      const dependency = load(found);
      // api.ts 의 실제 도우미는 그대로 두고 요청만 가짜로 바꾼다.
      return found.pathname.endsWith("/admin/llmops/api.ts")
        ? { ...dependency, load: path_ => request("GET", path_), send: (path_, method, body) => request(method, path_, body) }
        : dependency;
    }, loaded, loaded.exports);
    cache.set(path.href, loaded.exports);
    return loaded.exports;
  };
  const source = [".tsx", ".ts"].map(ext => new URL(file + ext, frontend)).find(candidate => existsSync(candidate));
  let Component = load(source)[component];
  let current = props;

  const render = () => {
    for (let turn = 0; ; turn++) {
      if (turn > 50) throw new Error("render loop");
      dirty = false; cursor = 0;
      tree = Component(current);
      if (dirty) continue;
      const run = [...pending.values()]; pending.clear();
      run.forEach(effect => effect());
      if (!dirty) return;
    }
  };
  const settle = async () => {
    for (let n = 0; n < 20; n++) {
      await new Promise(resolve => setImmediate(resolve));
      if (dirty) render();
    }
  };
  const all = () => nodes(tree).filter(item => typeof item === "object");
  const find = predicate => all().find(predicate);
  const button = label => find(node => node.type === "button" && (text(node) === label || node.props["aria-label"] === label));
  const act = async fn => { fn(); render(); await settle(); };

  return {
    calls, find, all, button, act,
    get tree() { return tree; },
    get url() { return here.pathname + here.search; },
    text: () => text(tree),
    async mount() { render(); await settle(); return this; },
    // 감싼 컴포넌트(Suspense 안쪽 등) 하나나 직접 만든 요소를 이 런타임의 루트로 바꿔 실행한다.
    async dive(target) {
      render();
      const element = typeof target === "string" ? find(node => typeof node.type === "function" && node.type.name === target) : target;
      Component = element.type; current = element.props; slots = []; pending.clear();
      return this.mount();
    },
    async setProps(next) { current = { ...current, ...next }; return act(() => {}); },
    click: label => act(() => {
      const found = typeof label === "string" ? button(label) : label;
      if (!found) throw new Error(`no button ${label}`);
      if (found.props.disabled) throw new Error(`disabled ${label}`);
      found.props.onClick?.({ preventDefault() {}, currentTarget: { parentElement: null } });
    }),
    change: (node, value) => act(() => node.props.onChange({ target: { value, checked: value }, currentTarget: { value, checked: value } })),
    fire: (node, handler, event) => act(() => node.props[handler](event)),
    flushTimers: () => act(() => { const run = [...timers.values()]; timers.clear(); run.forEach(fn => fn()); }),
    press: (key, target = { tagName: "BODY" }) => act(() => {
      const event = { key, target, repeat: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, preventDefault() {} };
      [...listeners].forEach(fn => fn(event));
    }),
  };
}

// 응답을 나중에 풀어 주는 약속.
export function deferred() {
  let resolve;
  const promise = new Promise(ok => { resolve = ok; });
  return { promise, resolve };
}
