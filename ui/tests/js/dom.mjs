// A minimal DOM, enough for the page's modules to build their elements and dialogs in node (see test.mjs).
class Node {
  constructor() { this.parentNode = null; this.childNodes = []; this.listeners = {}; }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(''); }
  set textContent(value) { this.childNodes = []; if (value !== '' && value !== null && value !== undefined) this.append(new Text(String(value))); }
  append(...nodes) {
    for (const node of nodes) {
      const child = node instanceof Node ? node : new Text(String(node));
      if (child.parentNode) child.parentNode.childNodes = child.parentNode.childNodes.filter((c) => c !== child);
      child.parentNode = this;
      this.childNodes.push(child);
    }
  }
  replaceChildren(...nodes) { for (const c of this.childNodes) c.parentNode = null; this.childNodes = []; this.append(...nodes); }
  remove() { if (this.parentNode) { this.parentNode.childNodes = this.parentNode.childNodes.filter((c) => c !== this); this.parentNode = null; } }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  removeEventListener() {}
  dispatch(type, extra = {}) {
    const event = { type, target: this, currentTarget: this, preventDefault() {}, stopPropagation() {}, ...extra };
    for (const fn of this.listeners[type] || []) fn(event);
    return event;
  }
  contains(other) { for (let n = other; n; n = n.parentNode) if (n === this) return true; return false; }
}
class Text extends Node {
  constructor(text) { super(); this.data = text; }
  get textContent() { return this.data; }
  set textContent(value) { this.data = String(value); }
  get outerHTML() { return this.data; }
}
class Element extends Node {
  constructor(tag) {
    super();
    this.tagName = tag.toUpperCase();
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.stored = null;   // what was assigned to .value; null = nothing yet
    this.checked = false;
    this.scrollTop = 0; this.scrollLeft = 0; this.scrollHeight = 0; this.clientHeight = 0; this.offsetLeft = 0;
  }
  // A select has the value of its selected option (the first one when none is marked), as in a browser.
  get value() {
    if (this.stored !== null) return this.stored;
    if (this.tagName !== 'SELECT') return '';
    const options = this.children.filter((child) => child.tagName === 'OPTION');
    const chosen = options.find((option) => 'selected' in option.attributes) || options[0];
    return chosen ? (chosen.attributes.value !== undefined ? chosen.attributes.value : chosen.textContent) : '';
  }
  set value(value) { this.stored = String(value); }
  // The attribute `hidden` and the property are one, as in a browser.
  get hidden() { return 'hidden' in this.attributes; }
  set hidden(value) { if (value) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name.startsWith('data-')) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = String(value);
    if (name === 'value') this.value = String(value);
  }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  get classList() {
    const names = () => (this.attributes.class || '').split(/\s+/).filter(Boolean);
    const set = (list) => this.setAttribute('class', list.join(' '));
    return {
      contains: (name) => names().includes(name),
      add: (...list) => set([...new Set([...names(), ...list])]),
      remove: (...list) => set(names().filter((name) => !list.includes(name))),
      toggle: (name, force) => {
        const has = names().includes(name);
        const want = force === undefined ? !has : Boolean(force);
        if (want !== has) set(want ? [...names(), name] : names().filter((other) => other !== name));
        return want;
      },
    };
  }
  removeAttribute(name) { delete this.attributes[name]; }
  get children() { return this.childNodes.filter((c) => c instanceof Element); }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get outerHTML() {
    const attrs = Object.entries(this.attributes).map(([k, v]) => ` ${k}="${v}"`).join('');
    const data = Object.entries(this.dataset).map(([k, v]) => ` data-${k}="${v}"`).join('');
    return `<${this.tagName.toLowerCase()}${attrs}${data}>${this.childNodes.map((c) => c.outerHTML).join('')}</${this.tagName.toLowerCase()}>`;
  }
  matches(selector) {
    if (selector === 'button') return this.tagName === 'BUTTON';
    const attr = selector.match(/^\[([\w-]+)\]$/);
    if (attr) return attr[1].startsWith('data-') ? attr[1].slice(5) in this.dataset : attr[1] in this.attributes;
    return this.tagName === selector.toUpperCase();
  }
  querySelectorAll(selector) {
    const found = [];
    const walk = (node) => { for (const c of node.children) { if (c.matches(selector)) found.push(c); walk(c); } };
    walk(this);
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  focus() { document.activeElement = this; }
  scrollIntoView() {}
  getBoundingClientRect() { return { left: 0, right: 0, top: 0, bottom: 0, width: 0, height: 0 }; }
  showModal() { this.open = true; }
  close() { this.open = false; this.dispatch('close'); }
  click() { this.dispatch('click'); }
}
const body = new Element('body');
const byId = {};
globalThis.Node = Node;
globalThis.document = {
  body,
  activeElement: null,
  createElement: (tag) => new Element(tag),
  createElementNS: (ns, tag) => new Element(tag),
  createTextNode: (text) => new Text(text),
  getElementById: (id) => (byId[id] ||= new Element('div')),
  addEventListener() {},
};
globalThis.window = { innerHeight: 800, innerWidth: 1200 };
globalThis.location = { hash: '', pathname: '/' };
globalThis.history = { replaceState() {} };

// Every text inside an element, for assertions.
export function text(node) { return node.textContent; }
// The buttons of the open dialogs, by label.
export function dialogs() { return body.children.filter((c) => c.tagName === 'DIALOG' && c.open); }
export function buttonsOf(node) { return node.querySelectorAll('button'); }
export function find(node, predicate) {
  const all = [];
  const walk = (n) => { for (const c of n.children) { all.push(c); walk(c); } };
  walk(node);
  return all.find(predicate) || null;
}
export { body };
