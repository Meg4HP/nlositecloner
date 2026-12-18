/* SiteCloner: local assets, live original APIs, no response replay. */
(() => {
  'use strict';
  const config = /*sitecloner-config*/__SITECLONER_CONFIG__;
  const meta = document.querySelector('meta[name="sitecloner-original-url"]');
  if (!meta || window.__sitecloner) return;
  const original = new URL(meta.content);
  const root = new URL('../', document.currentScript.src);
  const documentAddress = location.href;
  const base = document.createElement('base');
  base.href = new URL('.', new URL(config.pages[original.href] || './', root)).href;
  document.head.prepend(base);
  const nativeReplace = history.replaceState.bind(history);
  nativeReplace(history.state, '', original.pathname + original.search + original.hash);
  const diagnostics = {root: root.href, original: original.href, fixes: [], warnings: []};
  window.__sitecloner = diagnostics;
  const originalPage = () => {
    const url = new URL(location.href);
    url.protocol = original.protocol;
    url.host = original.host;
    return url;
  };
  function online(input) {
    const value = input instanceof URL ? input.href : String(input);
    const result = new URL(value, originalPage());
    if (result.origin === location.origin) {
      result.protocol = original.protocol;
      result.host = original.host;
    }
    return result.href;
  }
  function localAsset(value, navigation = false) {
    if (typeof value !== 'string' || /^(data:|blob:|javascript:|mailto:|tel:|#)/i.test(value)) return value;
    let absolute;
    try { absolute = new URL(value, originalPage()); } catch { return value; }
    const originalAddress = new URL(online(absolute.href));
    const endpoint = originalAddress.origin + originalAddress.pathname;
    if (config.apis.includes(endpoint) || /\/(api|apis|graphql|rpc|rest)(\/|$)/i.test(originalAddress.pathname)) {
      return originalAddress.href;
    }
    if (absolute.origin === location.origin) return value;
    const key = absolute.href.split('#')[0];
    const target = navigation ? config.pages[absolute.href] : config.resources[key];
    return target ? new URL(target, root).href + (navigation ? '' : absolute.search + absolute.hash) : (!navigation && absolute.origin === original.origin ? absolute.href : value);
  }
  diagnostics.page = value => localAsset(value, true);
  // Only request URLs are adapted. Methods, headers, credentials, bodies and
  // response handling stay with the original code and the original services.
  const nativeFetch = window.fetch;
  if (nativeFetch) window.fetch = function(input, options) {
    try {
      if (input instanceof Request) {
        const target = online(input.url);
        return nativeFetch.call(this, target === input.url ? input : new Request(target, input), options);
      }
      return nativeFetch.call(this, online(input), options);
    } catch (error) { return Promise.reject(error); }
  };
  const nativeOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    return nativeOpen.call(this, method, online(url), ...rest);
  };
  if (window.EventSource) {
    const Native = window.EventSource;
    window.EventSource = class extends Native {
      constructor(url, options) { super(online(url), options); }
    };
  }
  if (window.WebSocket) {
    const Native = window.WebSocket;
    window.WebSocket = class extends Native {
      constructor(url, protocols) {
        const target = new URL(String(url), originalPage());
        if (target.origin === location.origin || !/^[a-z]+:/i.test(String(url))) {
          target.host = original.host;
          target.protocol = original.protocol === 'https:' ? 'wss:' : 'ws:';
        }
        super(target.href, protocols);
      }
    };
  }
  if (navigator.sendBeacon) {
    const nativeBeacon = navigator.sendBeacon.bind(navigator);
    navigator.sendBeacon = (url, body) => nativeBeacon(online(url), body);
  }
  for (const name of ['pushState', 'replaceState']) {
    const method = history[name].bind(history);
    history[name] = function(state, unused, url) {
      if (url != null) {
        const target = new URL(String(url), originalPage());
        if (target.origin === original.origin) url = target.pathname + target.search + target.hash;
      }
      return method(state, unused, url);
    };
  }
  const nativeAttribute = Element.prototype.setAttribute;
  Element.prototype.setAttribute = function(name, value) {
    const key = String(name).toLowerCase();
    if (key === 'src' || key === 'poster' || key === 'href') {
      value = localAsset(String(value), this.tagName === 'A');
    }
    return nativeAttribute.call(this, name, value);
  };
  for (const [type, property] of [[HTMLScriptElement, 'src'], [HTMLLinkElement, 'href'],
      [HTMLImageElement, 'src'], [HTMLSourceElement, 'src'], [HTMLVideoElement, 'poster'],
      [HTMLAnchorElement, 'href']]) {
    const descriptor = Object.getOwnPropertyDescriptor(type.prototype, property);
    if (!descriptor || !descriptor.set) continue;
    Object.defineProperty(type.prototype, property, {...descriptor, set(value) {
      descriptor.set.call(this, localAsset(String(value), type === HTMLAnchorElement));
    }});
  }
  // Conservative conventional repair: only explicit local ARIA controls whose
  // original handler did not change their state. No form submission or API data.
  const visible = element => !element.hidden && getComputedStyle(element).display !== 'none' && getComputedStyle(element).visibility !== 'hidden';
  document.addEventListener('click', event => {
    const control = event.target.closest('button[aria-controls], [role="tab"][aria-controls]');
    if (!control || control.disabled || control.closest('form')) return;
    const target = document.getElementById(control.getAttribute('aria-controls'));
    if (!target) return;
    const before = [control.getAttribute('aria-expanded'), control.getAttribute('aria-selected'), visible(target)];
    setTimeout(() => {
      const after = [control.getAttribute('aria-expanded'), control.getAttribute('aria-selected'), visible(target)];
      if (JSON.stringify(before) !== JSON.stringify(after)) return;
      if (control.getAttribute('role') === 'tab') {
        const group = control.closest('[role="tablist"]');
        if (!group) return;
        for (const tab of group.querySelectorAll('[role="tab"][aria-controls]')) {
          const panel = document.getElementById(tab.getAttribute('aria-controls'));
          tab.setAttribute('aria-selected', String(tab === control));
          if (panel) panel.hidden = tab !== control;
        }
      } else {
        target.hidden = before[2];
        control.setAttribute('aria-expanded', String(!before[2]));
      }
      diagnostics.fixes.push('aria-control');
    }, 180);
  }, true);
})();