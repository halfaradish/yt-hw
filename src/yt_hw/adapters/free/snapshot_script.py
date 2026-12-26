# ruff: noqa: E501
"""Browser-side snapshot script for free mode.

The script only reads the current frame's DOM; it never navigates or clicks.
It returns text, labeled element candidates, optional filtering results and
visible-only human-attention signals. The Python driver validates options and
turns error markers into user-facing errors.
"""

SNAPSHOT_JS = r"""
(options) => {
  const opts = options || {};
  const refAttr = 'data-yt-hw-free-ref';
  const maxElements = typeof opts.max_elements === 'number' ? opts.max_elements : 300;
  const maxText = typeof opts.max_chars === 'number' ? opts.max_chars : 12000;
  const maxName = 200;
  const maxAncestorName = 160;
  const grep = typeof opts.grep === 'string' && opts.grep ? opts.grep : null;
  const selector = typeof opts.selector === 'string' && opts.selector ? opts.selector : null;
  const norm = (value) => (value || '').replace(/\s+/g, ' ').trim();
  document.querySelectorAll('[' + refAttr + ']').forEach((el) => el.removeAttribute(refAttr));
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden'
        || style.visibility === 'collapse') {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const labelText = (el) => {
    if (el.labels && el.labels.length) return norm(el.labels[0].innerText);
    if (el.id) {
      const labels = document.querySelectorAll('label[for]');
      for (const label of labels) {
        if (label.getAttribute('for') === el.id) return norm(label.innerText);
      }
    }
    const closest = typeof el.closest === 'function' ? el.closest('label') : null;
    return closest ? norm(closest.innerText) : '';
  };
  const ownName = (el) => {
    const aria = norm(el.getAttribute('aria-label'));
    if (aria) return aria;
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy.split(/\s+/)
        .map((id) => document.getElementById(id))
        .filter(Boolean)
        .map((node) => norm(node.innerText));
      const joined = norm(parts.join(' '));
      if (joined) return joined;
    }
    const labelled = labelText(el);
    if (labelled) return labelled;
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      const placeholder = norm(el.getAttribute('placeholder'));
      if (placeholder) return placeholder;
      const title = norm(el.getAttribute('title'));
      if (title) return title;
      if (tag === 'input' && ['button', 'submit', 'reset'].includes(el.type)) {
        return norm(el.value);
      }
      return norm(el.getAttribute('name'));
    }
    const text = norm(el.innerText);
    if (text) return text;
    const title = norm(el.getAttribute('title'));
    if (title) return title;
    return norm(el.getAttribute('alt'));
  };
  const roleOf = (el) => {
    const explicit = (el.getAttribute('role') || '').trim().split(/\s+/)[0];
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return el.hasAttribute('href') ? 'link' : 'generic';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (['button', 'submit', 'reset', 'image'].includes(type)) return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'file') return 'file';
      if (type === 'range') return 'slider';
      if (type === 'number') return 'spinbutton';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return 'generic';
  };
  const interactiveSelector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'textarea', 'select', 'summary',
    '[role="button"]', '[role="link"]', '[role="checkbox"]', '[role="radio"]', '[role="tab"]',
    '[role="menuitem"]', '[role="option"]', '[role="switch"]', '[role="textbox"]',
    '[role="searchbox"]', '[role="combobox"]', '[role="slider"]', '[role="spinbutton"]',
    '[contenteditable="true"]', '[contenteditable=""]',
    '[tabindex]:not([tabindex="-1"])', '[onclick]', '[aria-controls]', '[aria-selected]',
    '[aria-expanded]', '[aria-haspopup]',
  ].join(',');
  const baseNodes = Array.from(document.querySelectorAll(interactiveSelector));
  const baseSet = new Set(baseNodes);
  const allNodes = document.body ? Array.from(document.body.querySelectorAll('*')) : [];
  const isPointerClickable = (el) => {
    const tag = el.tagName.toLowerCase();
    if (['html', 'body', 'script', 'style', 'noscript', 'option', 'optgroup'].includes(tag)) {
      return false;
    }
    if (!isVisible(el)) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.cursor !== 'pointer') return false;
    const parent = el.parentElement;
    if (parent) {
      const parentStyle = window.getComputedStyle(parent);
      if (parentStyle && parentStyle.cursor === 'pointer') return false;
    }
    const text = norm(el.innerText);
    if (!text || text.length > maxAncestorName) return false;
    const rect = el.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    if (vw > 0 && vh > 0 && rect.width > vw * 0.98 && rect.height > vh * 0.6) return false;
    return true;
  };
  // A pointer container is a click target in its own right even when it contains
  // small controls (for example a card with a top-right overflow menu). Its
  // descendants get their own entries only when they are real base controls.
  const pointerSet = new Set();
  for (const el of allNodes) {
    if (!baseSet.has(el) && isPointerClickable(el)) pointerSet.add(el);
  }
  const candidateSet = new Set(baseNodes);
  pointerSet.forEach((el) => candidateSet.add(el));
  const menuToken = /(?:^|[-_])(?:dropdown|menu|more|overflow|ellipsis)(?:[-_]|$)/i;
  const isMenuTrigger = (el) => {
    if (el.hasAttribute('aria-haspopup')) return true;
    if (el.tagName.toLowerCase() === 'select') return false;
    for (const attr of ['class', 'id']) {
      const tokens = (el.getAttribute(attr) || '').split(/\s+/);
      for (const token of tokens) {
        if (menuToken.test(token)) return true;
      }
    }
    return false;
  };
  const hasOtherCandidateIn = (ancestor, el) => {
    for (const cand of candidateSet) {
      if (cand === el || el.contains(cand)) continue;
      if (!ancestor.contains(cand)) continue;
      if (isVisible(cand)) return true;
    }
    return false;
  };
  const ancestorText = (el) => {
    let node = el.parentElement;
    let steps = 0;
    while (node && node !== document.body && node !== document.documentElement && steps < 6) {
      // Never borrow a whole card's text for an overflow/menu trigger or for a
      // control that lives inside a separately clickable card body.
      if (pointerSet.has(node) || isMenuTrigger(node)) return '';
      if (isVisible(node)) {
        const text = norm(node.innerText);
        if (text) {
          if (text.length > maxAncestorName) return '';
          if (hasOtherCandidateIn(node, el)) return '';
          return text;
        }
      }
      node = node.parentElement;
      steps += 1;
    }
    return '';
  };
  const accessibleName = (el, role) => {
    const own = ownName(el);
    const menuTrigger = isMenuTrigger(el);
    if (own) {
      if (menuTrigger && own.length <= 4 && !/[\p{L}\p{N}]/u.test(own)) return '菜单';
      return own;
    }
    const tag = el.tagName.toLowerCase();
    const fallbackRoles = ['button', 'link', 'tab', 'menuitem', 'option', 'checkbox', 'radio',
      'switch', 'clickable'];
    if (tag === 'button' || fallbackRoles.includes(role)) {
      if (menuTrigger) return '菜单';
      return ancestorText(el);
    }
    return '';
  };

  let scopeRoots = null;
  if (selector) {
    let matches;
    try {
      matches = Array.from(document.querySelectorAll(selector));
    } catch (err) {
      return { error: 'invalid_selector' };
    }
    if (!matches.length) return { error: 'selector_not_found' };
    scopeRoots = matches.filter((root) => !matches.some((other) => other !== root && other.contains(root)));
  }
  const inScope = (el) => !scopeRoots || scopeRoots.some((root) => root === el || root.contains(el));

  const rawItems = [];
  for (const el of allNodes) {
    if (!candidateSet.has(el) || !inScope(el) || !isVisible(el)) continue;
    let role = roleOf(el);
    if (role === 'hidden') continue;
    if (!baseSet.has(el) && role === 'generic') role = 'clickable';
    if (role === 'generic' && (el.hasAttribute('aria-selected') || el.hasAttribute('aria-expanded')
        || el.hasAttribute('aria-controls') || el.hasAttribute('aria-haspopup'))) {
      role = 'clickable';
    }
    if (isMenuTrigger(el) && (role === 'generic' || role === 'clickable')) role = 'button';
    const tag = el.tagName.toLowerCase();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    const item = { role: role, name: accessibleName(el, role).slice(0, maxName) };
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      if (type !== 'checkbox' && type !== 'radio') {
        if (type !== 'password' && type !== 'file') {
          item.value = String(el.value || '').slice(0, 500);
        }
      }
      if (type === 'checkbox' || type === 'radio') item.checked = Boolean(el.checked);
    }
    if (el.disabled === true || el.getAttribute('aria-disabled') === 'true') item.disabled = true;
    if (tag === 'a') {
      const href = el.getAttribute('href');
      if (href && !/^javascript:/i.test(href)) item.href = href.slice(0, 500);
    }
    if (el.getAttribute('aria-selected') === 'true'
        || (el.hasAttribute('aria-current') && el.getAttribute('aria-current') !== 'false')) {
      item.selected = true;
    }
    const expanded = el.getAttribute('aria-expanded');
    if (expanded === 'true' || expanded === 'false') item.expanded = expanded === 'true';
    if (isMenuTrigger(el)) item.haspopup = true;
    rawItems.push({ el: el, item: item });
  }

  const grepNeedle = grep ? grep.toLowerCase() : null;
  const filtered = grepNeedle
    ? rawItems.filter(({ item }) => {
        const haystack = [item.name, item.value]
          .filter((part) => typeof part === 'string')
          .join(' ')
          .toLowerCase();
        return haystack.includes(grepNeedle);
      })
    : rawItems;
  const elementsTruncated = filtered.length > maxElements;
  const elements = [];
  for (const { el, item } of filtered.slice(0, maxElements)) {
    const ref = 'e' + (elements.length + 1);
    el.setAttribute(refAttr, ref);
    elements.push({ ref: ref, ...item });
  }

  let rawText = '';
  if (scopeRoots) {
    rawText = scopeRoots.map((root) => root.innerText || '').join('\n\n');
  } else {
    rawText = document.body ? document.body.innerText || '' : '';
  }
  let text = rawText;
  let grepMatches = null;
  if (grep) {
    const needle = grep.toLowerCase();
    const lines = rawText.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const matched = lines.filter((line) => line.toLowerCase().includes(needle));
    grepMatches = matched.length;
    text = matched.join('\n');
  }
  const textTruncated = text.length > maxText;
  if (textTruncated) text = text.slice(0, maxText);

  const attentionRules = [
    {
      kind: 'verification',
      pattern: /(?:请完成(?:安全|人机)?验证|安全验证|人机验证|滑块验证|拖动.{0,8}滑块|向右滑动|滑动验证|请输入(?:短信|图形|图片)?验证码|验证码(?:错误|已过期|已发送)|captcha)/i,
    },
    {
      kind: 'login',
      pattern: /(?:登录已过期|登录过期|请重新登录|请先登录|扫码登录|二维码登录|手机号登录|密码登录|账号密码登录|登录后继续|重新登录)/i,
    },
    {
      kind: 'risk_control',
      pattern: /(?:操作(?:过于|太)频繁|请求(?:过于|太)频繁|访问(?:过于|太)频繁|操作频繁|系统繁忙|请稍后再试|访问被拒绝|账号存在异常|账号异常|异常访问|too many requests|rate limit)/i,
    },
  ];
  const domSignalPattern = /(?:captcha|geetest|tcaptcha|slider[-_]?(?:verify|captcha)|verify[-_]?(?:slider|captcha|code)|安全验证|滑块验证|图形验证码|请输入验证码|验证码)/i;
  const visibleInViewport = (el) => {
    if (!isVisible(el)) return false;
    const rect = el.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    return rect.right > 0 && rect.bottom > 0 && rect.left < vw && rect.top < vh;
  };
  const collectAttention = () => {
    const findings = new Map();
    const add = (kind, evidence) => {
      const sample = norm(evidence).slice(0, 100);
      if (!sample) return;
      if (!findings.has(kind)) findings.set(kind, []);
      const bucket = findings.get(kind);
      if (bucket.length < 4 && !bucket.includes(sample)) bucket.push(sample);
    };
    if (!document.body) return [];
    for (const el of Array.from(document.body.querySelectorAll('*'))) {
      if (!visibleInViewport(el)) continue;
      const tag = el.tagName.toLowerCase();
      if (['script', 'style', 'noscript', 'option'].includes(tag)) continue;
      for (const attr of ['aria-label', 'placeholder', 'title', 'id', 'class']) {
        const value = el.getAttribute(attr) || '';
        const match = value.match(domSignalPattern);
        if (match) add('verification', attr + ': ' + match[0].slice(0, 60));
      }
      if (tag === 'iframe') {
        for (const attr of ['title', 'name', 'id', 'class', 'src']) {
          const value = el.getAttribute(attr) || '';
          const match = value.match(domSignalPattern);
          if (match) add('verification', 'iframe ' + attr + ': ' + match[0].slice(0, 60));
        }
      }
      const rawContent = el.textContent || '';
      if (!rawContent.trim() || rawContent.length > 600) continue;
      const rendered = norm(el.innerText);
      if (!rendered || rendered.length > 240) continue;
      for (const rule of attentionRules) {
        if (rule.pattern.test(rendered)) add(rule.kind, rendered.slice(0, 120));
      }
    }
    if (!findings.has('login')) {
      const passwordFields = Array.from(document.querySelectorAll('input[type="password"]'))
        .filter(visibleInViewport);
      if (passwordFields.length) {
        const loginControl = Array.from(
          document.querySelectorAll('button, [role="button"], input[type="submit"], a')
        ).filter(visibleInViewport).some((el) => {
          const raw = el.tagName.toLowerCase() === 'input' ? el.value : el.innerText;
          const label = norm(raw);
          return label === '登录' || label === '登 录' || label.startsWith('登录') || label === '立即登录';
        });
        if (loginControl) add('login', '页面包含可见的登录表单');
      }
    }
    return Array.from(findings.entries()).map(([kind, evidence]) => ({ kind: kind, evidence: evidence }));
  };

  return {
    url: location.href,
    title: document.title || '',
    text: text,
    text_truncated: textTruncated,
    elements: elements,
    elements_truncated: elementsTruncated,
    grep_matches: grepMatches,
    attention: collectAttention(),
  };
}
"""
