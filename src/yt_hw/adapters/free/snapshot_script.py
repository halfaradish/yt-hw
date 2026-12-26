# ruff: noqa: E501
"""Browser-side scripts for free mode.

The snapshot script only reads the current frame's DOM; it never navigates or
clicks. It returns text, labeled element candidates (including pointer-styled
and card/container click targets), optional filtering results, readiness/canvas
signals and visible-only human-attention signals. The text-click script only
marks a matching clickable element so the Python driver can click it through
Playwright; it does not click by itself. The Python driver validates options and
turns error markers into user-facing errors.
"""

_COMMON_JS = r"""
  const opts = options || {};
  const refAttr = 'data-yt-hw-free-ref';
  const textTargetAttr = 'data-yt-hw-free-text-target';
  const maxName = 200;
  const maxAncestorName = 160;
  const maxCardText = 240;
  const grep = typeof opts.grep === 'string' && opts.grep ? opts.grep : null;
  const selector = typeof opts.selector === 'string' && opts.selector ? opts.selector : null;
  const maxText = Number.isFinite(opts.max_chars) ? opts.max_chars : 12000;
  const maxElements = Number.isFinite(opts.max_elements) ? opts.max_elements : 300;
  const refStart = Number.isInteger(opts.ref_start) && opts.ref_start > 0 ? opts.ref_start : 1;
  const norm = (value) => (value || '').replace(/\s+/g, ' ').trim();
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
  // Card/container fallback: real course lists often attach click handlers to
  // cards without cursor:pointer or semantic roles. Only short, block-level
  // containers without visible interactive/pointer descendants qualify. A
  // non-pointer card that contains a real button is deliberately skipped so the
  // button keeps its own entry and the card does not swallow its label.
  const specificCardToken = /^(?:cards?|items?|tiles?|panels?|lessons?|courses?|chapters?|tasks?|homeworks?|assignments?|modules?|units?|products?|articles?|entries?|blocks?)$/i;
  const genericContainerToken = /^(?:list|grid|row|rows|cell|container|containers|wrap|wrapper|box|section|group|groups)$/i;
  const nonCardTags = new Set([
    'html', 'body', 'script', 'style', 'noscript', 'option', 'optgroup', 'a', 'button',
    'input', 'textarea', 'select', 'summary', 'label', 'img', 'svg', 'path', 'br', 'hr',
    'iframe', 'canvas', 'video', 'audio',
  ]);
  const splitTokens = (value) => {
    const parts = (value || '')
      .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
      .replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2')
      .split(/[^A-Za-z0-9]+/)
      .filter(Boolean);
    const tokens = parts.map((part) => part.toLowerCase());
    while (tokens.length > 1 && /^\d+$/.test(tokens[tokens.length - 1])) tokens.pop();
    if (tokens.length > 1 && tokens[tokens.length - 1] === 's') tokens.pop();
    return tokens;
  };
  const cardKindOf = (el) => {
    let kind = null;
    const consider = (name) => {
      const tokens = splitTokens(name);
      if (!tokens.length) return;
      const last = tokens[tokens.length - 1];
      if (specificCardToken.test(last)) kind = 'specific';
      else if (!kind && genericContainerToken.test(last)) kind = 'generic';
    };
    if (el.id) consider(el.id);
    for (const name of Array.from(el.classList || [])) consider(name);
    return kind;
  };
  const isCardCandidate = (el) => {
    const tag = el.tagName.toLowerCase();
    if (nonCardTags.has(tag)) return false;
    if (baseSet.has(el) || pointerSet.has(el)) return false;
    if (!isVisible(el)) return false;
    const kind = cardKindOf(el);
    if (!kind) return false;
    const display = (window.getComputedStyle(el).display || '');
    if (display === 'inline' || display === 'contents') return false;
    const text = norm(el.innerText);
    if (!text || text.length > maxCardText) return false;
    const rect = el.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    if (vw > 0 && vh > 0 && rect.width > vw * 0.98 && rect.height > vh * 0.6) return false;
    for (const child of el.querySelectorAll('*')) {
      if ((baseSet.has(child) || pointerSet.has(child)) && isVisible(child)) return false;
    }
    return true;
  };
  const specificCards = [];
  const genericCards = [];
  for (const el of allNodes) {
    if (!isCardCandidate(el)) continue;
    if (cardKindOf(el) === 'specific') specificCards.push(el);
    else genericCards.push(el);
  }
  const cardSet = new Set();
  const overlapsAcceptedCard = (el) => {
    for (const other of cardSet) {
      if (other === el || other.contains(el) || el.contains(other)) return true;
    }
    return false;
  };
  // Specific cards: outermost wins; nested specific/generic candidates collapse
  // into their enclosing card. Generic containers: innermost wins, and any
  // container overlapping an accepted card is skipped.
  for (const el of specificCards) {
    if (overlapsAcceptedCard(el)) continue;
    cardSet.add(el);
  }
  for (let index = genericCards.length - 1; index >= 0; index -= 1) {
    const el = genericCards[index];
    if (overlapsAcceptedCard(el)) continue;
    cardSet.add(el);
  }
  const candidateSet = new Set(baseNodes);
  pointerSet.forEach((el) => candidateSet.add(el));
  cardSet.forEach((el) => candidateSet.add(el));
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
  const collectState = () => {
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
      if (!scopeRoots.length) scopeRoots = matches;
    }
    const inScope = (el) => !scopeRoots || scopeRoots.some((root) => root === el || root.contains(el));
    const rawItems = [];
    for (const el of allNodes) {
      if (!candidateSet.has(el) || !inScope(el) || !isVisible(el)) continue;
      let role = roleOf(el);
      if (role === 'hidden') continue;
      if (role === 'generic') role = 'clickable';
      if (role === 'generic' && (el.hasAttribute('aria-selected') || el.hasAttribute('aria-expanded')
          || el.hasAttribute('aria-controls') || el.hasAttribute('aria-haspopup'))) {
        role = 'clickable';
      }
      if (isMenuTrigger(el) && (role === 'generic' || role === 'clickable')) role = 'button';
      const tag = el.tagName.toLowerCase();
      const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
      const item = { role: role, name: accessibleName(el, role).slice(0, maxName) };
      if (cardSet.has(el)) item.kind = 'card';
      else if (pointerSet.has(el)) item.kind = 'pointer';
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
    return { scopeRoots: scopeRoots, rawItems: rawItems };
  };
  const detectPageState = () => {
    const readyState = document.readyState || 'loading';
    let loading = readyState !== 'complete';
    if (!loading) {
      const busyRoots = [document.documentElement, document.body].filter(Boolean);
      for (const root of busyRoots) {
        if (root.getAttribute && root.getAttribute('aria-busy') === 'true' && isVisible(root)) {
          loading = true;
          break;
        }
      }
    }
    if (!loading) {
      const loadingToken = /(?:^|[-_])(?:loading|loader|spinners?|skeletons?|preloader|spin)(?:[-_]|$)/i;
      for (const el of allNodes) {
        if (!isVisible(el)) continue;
        const tag = el.tagName.toLowerCase();
        if (['script', 'style', 'noscript', 'option', 'optgroup', 'html', 'body'].includes(tag)) continue;
        const rawClass = el.getAttribute('class') || '';
        const rawId = el.getAttribute('id') || '';
        if ((rawClass && loadingToken.test(rawClass)) || (rawId && loadingToken.test(rawId))) {
          loading = true;
          break;
        }
      }
    }
    let canvasCount = 0;
    for (const el of Array.from(document.querySelectorAll('canvas'))) {
      if (isVisible(el)) canvasCount += 1;
    }
    return {
      ready_state: readyState,
      loading: loading,
      ready: readyState === 'complete' && !loading,
      canvas_count: canvasCount,
      canvas_detected: canvasCount > 0,
    };
  };
"""

_SNAPSHOT_BODY_JS = r"""
  document.querySelectorAll('[' + refAttr + ']').forEach((el) => el.removeAttribute(refAttr));
  const state = collectState();
  if (state.error) return { error: state.error };
  const scopeRoots = state.scopeRoots;
  const rawItems = state.rawItems;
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
  for (const entry of filtered.slice(0, maxElements)) {
    const ref = 'e' + (refStart + elements.length);
    entry.el.setAttribute(refAttr, ref);
    entry.ref = ref;
    elements.push({ ref: ref, ...entry.item });
  }

  let rawText = '';
  if (scopeRoots) {
    rawText = scopeRoots.map((root) => root.innerText || '').join('\n\n');
  } else {
    rawText = document.body ? document.body.innerText || '' : '';
  }
  let text = rawText;
  let grepMatches = null;
  let matchedLines = [];
  if (grep) {
    const needle = grep.toLowerCase();
    const lines = rawText.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    matchedLines = lines.filter((line) => line.toLowerCase().includes(needle));
    grepMatches = matchedLines.length;
    text = matchedLines.join('\n');
  }
  const textTruncated = text.length > maxText;
  if (textTruncated) text = text.slice(0, maxText);

  let textHits = null;
  let grepHint = null;
  if (grep) {
    const needleLower = grep.toLowerCase();
    textHits = [];
    const usedRefs = new Set();
    const findEntryForLine = (line) => {
      const lineLower = line.toLowerCase();
      let contains = null;
      for (const entry of filtered) {
        const name = entry.item.name;
        if (!name) continue;
        const lower = name.toLowerCase();
        if (lower === lineLower) return entry;
        if (!contains && (lower.includes(lineLower) || lineLower.includes(lower))) contains = entry;
      }
      return contains;
    };
    for (const line of matchedLines) {
      const entry = findEntryForLine(line);
      const hit = {
        text: line,
        clickable: Boolean(entry),
        ref: entry && entry.ref ? entry.ref : null,
      };
      textHits.push(hit);
      if (hit.ref) usedRefs.add(hit.ref);
    }
    for (const entry of filtered) {
      const name = entry.item.name || '';
      const value = typeof entry.item.value === 'string' ? entry.item.value : '';
      const nameMatch = name.toLowerCase().includes(needleLower);
      const valueMatch = value.toLowerCase().includes(needleLower);
      if (!nameMatch && !valueMatch) continue;
      const hitText = nameMatch ? name : value;
      if (entry.ref && usedRefs.has(entry.ref)) continue;
      const already = textHits.some((hit) => (
        entry.ref ? hit.ref === entry.ref : hit.clickable && hit.text.toLowerCase() === hitText.toLowerCase()
      ));
      if (already) continue;
      const hit = { text: hitText, clickable: true, ref: entry.ref || null };
      textHits.push(hit);
      if (hit.ref) usedRefs.add(hit.ref);
    }
    const clickableHits = textHits.filter((hit) => hit.clickable);
    const plainHits = textHits.filter((hit) => !hit.clickable);
    const hintParts = [];
    if (clickableHits.length) {
      const described = [];
      const seenDescriptions = new Set();
      for (const hit of clickableHits) {
        const key = (hit.ref || '') + '|' + hit.text;
        if (seenDescriptions.has(key)) continue;
        seenDescriptions.add(key);
        const shortened = hit.text.length > 40 ? hit.text.slice(0, 40) + '…' : hit.text;
        described.push(
          hit.ref
            ? '「' + shortened + '」(ref ' + hit.ref + ')'
            : '「' + shortened + '」(超出 --max-elements 截断，未分配 ref)'
        );
        if (described.length >= 3) break;
      }
      const firstRefHit = clickableHits.find((hit) => hit.ref);
      hintParts.push('找到文本「' + grep + '」对应的可点击目标：' + described.join('、') + '。');
      if (firstRefHit) {
        hintParts.push('可直接运行 `yt-hw free click --text ' + grep + '` 或 `yt-hw free click --ref ' + firstRefHit.ref + '` 点击。');
      } else {
        hintParts.push('匹配元素因超出 --max-elements 截断而未分配 ref；请增大 --max-elements 或缩小 --selector，或直接运行 `yt-hw free click --text ' + grep + '`。');
      }
      if (plainHits.length) {
        hintParts.push('另有 ' + plainHits.length + ' 行匹配文本不可点击；若目标不是上述元素，请用 `yt-hw free shot` 查看后按坐标点击。');
      }
    } else if (plainHits.length) {
      hintParts.push('找到文本「' + grep + '」，但匹配内容不可点击（不在可点击元素或卡片中），无法按 ref 点击；请用 `yt-hw free shot` 查看截图后改用 `yt-hw free click --x/--y` 按坐标点击，或检查内容是否在 iframe 中（`yt-hw free frames`）。');
    } else {
      hintParts.push('当前 frame 未找到文本「' + grep + '」；请先运行 `yt-hw free snapshot` 核对文本，或检查内容是否在 iframe 中（`yt-hw free frames`）。');
    }
    grepHint = hintParts.join(' ');
  }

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

  const pageState = detectPageState();
  const result = {
    url: location.href,
    title: document.title || '',
    text: text,
    text_truncated: textTruncated,
    elements: elements,
    elements_truncated: elementsTruncated,
    grep_matches: grepMatches,
    attention: collectAttention(),
    ready: pageState.ready,
    ready_state: pageState.ready_state,
    loading: pageState.loading,
    canvas_count: pageState.canvas_count,
    canvas_detected: pageState.canvas_detected,
  };
  if (grep) {
    result.text_hits = textHits;
    result.grep_hint = grepHint;
  }
  return result;
"""

_CLICK_TEXT_BODY_JS = r"""
  document.querySelectorAll('[' + textTargetAttr + ']').forEach((el) => el.removeAttribute(textTargetAttr));
  const state = collectState();
  if (state.error) return { error: state.error };
  const needle = norm(opts.text).toLowerCase();
  if (!needle) return { found: false, text_present: false, disabled: false };
  const isElementDisabled = (el, item) => {
    if (item.disabled === true || el.disabled === true) return true;
    if (el.getAttribute('aria-disabled') === 'true') return true;
    if (typeof el.closest === 'function' && el.closest('[aria-disabled="true"], fieldset[disabled]')) {
      return true;
    }
    return false;
  };
  const candidates = [];
  for (let index = 0; index < state.rawItems.length; index += 1) {
    const entry = state.rawItems[index];
    const el = entry.el;
    const item = entry.item;
    const nameText = (item.name || '').toLowerCase();
    const visibleText = norm(el.innerText || '').toLowerCase();
    const valueText = typeof item.value === 'string' ? item.value.toLowerCase() : '';
    const inputValue = el.tagName.toLowerCase() === 'input' && typeof el.value === 'string'
      ? norm(el.value).toLowerCase()
      : '';
    const matches = (
      nameText.includes(needle)
      || visibleText.includes(needle)
      || valueText.includes(needle)
      || inputValue.includes(needle)
    );
    if (!matches) continue;
    const exact = nameText === needle || visibleText === needle || valueText === needle || inputValue === needle;
    candidates.push({
      el: el,
      item: item,
      index: index,
      exact: exact,
      disabled: isElementDisabled(el, item),
      nameLength: (nameText || visibleText || valueText).length,
    });
  }
  if (!candidates.length) {
    const bodyText = norm(document.body ? document.body.innerText : '').toLowerCase();
    return {
      found: false,
      text_present: Boolean(bodyText && bodyText.includes(needle)),
      disabled: false,
    };
  }
  const enabled = candidates.filter((candidate) => !candidate.disabled);
  if (!enabled.length) {
    return { found: false, text_present: true, disabled: true };
  }
  enabled.sort((a, b) => {
    if (a.exact !== b.exact) return a.exact ? -1 : 1;
    if (a.nameLength !== b.nameLength) return a.nameLength - b.nameLength;
    return a.index - b.index;
  });
  const chosen = enabled[0];
  chosen.el.setAttribute(textTargetAttr, '1');
  return {
    found: true,
    name: chosen.item.name || '',
    role: chosen.item.role || '',
    kind: chosen.item.kind || '',
    exact: chosen.exact,
  };
"""

_PAGE_STATE_BODY_JS = r"""
  return detectPageState();
"""

_PAGE_READY_BODY_JS = r"""
  return detectPageState().ready;
"""

SNAPSHOT_JS = "(options) => {\n" + _COMMON_JS + _SNAPSHOT_BODY_JS + "\n}\n"
CLICK_TEXT_JS = "(options) => {\n" + _COMMON_JS + _CLICK_TEXT_BODY_JS + "\n}\n"
PAGE_STATE_JS = "(options) => {\n" + _COMMON_JS + _PAGE_STATE_BODY_JS + "\n}\n"
PAGE_READY_JS = "(options) => {\n" + _COMMON_JS + _PAGE_READY_BODY_JS + "\n}\n"
