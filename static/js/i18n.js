(function () {
  let catalog = window.SMARTGRAM_I18N || null;
  let catalogPromise = null;
  const STORAGE_KEY = 'smartgram_lang';

  function loadCatalog() {
    if (catalog) return Promise.resolve(catalog);
    if (catalogPromise) return catalogPromise;
    catalogPromise = fetch('/api/i18n/catalog', { credentials: 'same-origin' })
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (data) {
        catalog = data || { keys: {}, en_to_kn: {}, kn_to_en: {} };
        window.SMARTGRAM_I18N = catalog;
        return catalog;
      })
      .catch(function () {
        catalog = { keys: {}, en_to_kn: {}, kn_to_en: {} };
        return catalog;
      });
    return catalogPromise;
  }

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
  }

  function applyDictionary(lang, activeCatalog) {
    const data = activeCatalog || catalog || { keys: {}, en_to_kn: {}, kn_to_en: {} };
    const activeLang = lang === 'kn' ? 'kn' : 'en';
    const keys = (data.keys && data.keys[activeLang]) || {};
    const phraseMap = activeLang === 'kn' ? (data.en_to_kn || {}) : (data.kn_to_en || {});

    document.documentElement.setAttribute('lang', activeLang);
    document.body.classList.toggle('lang-kn', activeLang === 'kn');

    // 1. Explicit data-i18n elements
    document.querySelectorAll('[data-i18n]').forEach(function (el) {
      const key = el.getAttribute('data-i18n');
      if (keys[key]) {
        el.textContent = keys[key];
      }
    });

    // 2. Explicit data-i18n-placeholder attributes
    document.querySelectorAll('[data-i18n-placeholder]').forEach(function (el) {
      const key = el.getAttribute('data-i18n-placeholder');
      if (keys[key]) {
        el.setAttribute('placeholder', keys[key]);
      }
    });

    // 2b. Phrase-based placeholder translation (never alters .value)
    document.querySelectorAll('input[placeholder], textarea[placeholder]').forEach(function (el) {
      if (el.hasAttribute('data-i18n-placeholder') || el.hasAttribute('data-no-i18n')) return;
      const ph = (el.getAttribute('placeholder') || '').replace(/\s+/g, ' ').trim();
      if (ph && phraseMap[ph]) {
        el.setAttribute('placeholder', phraseMap[ph]);
      }
    });

    // 3. Phrase-level translation on static UI text nodes (never touches input/textarea values)
    function lookupPhrase(text) {
      if (phraseMap[text]) return phraseMap[text];
      const normalized = text.replace(/\s+/g, ' ').trim();
      if (phraseMap[normalized]) return phraseMap[normalized];
      // Preserve leading symbols/emojis or trailing arrow while translating inner text
      const match = normalized.match(/^([^\p{L}\p{N}]*)([\p{L}\p{N}].*?)([^\p{L}\p{N}?]*)$/u);
      if (match) {
        const core = (match[2] + (match[3] === '?' ? '?' : '')).trim();
        const suffix = match[3] === '?' ? '' : match[3];
        if (phraseMap[core]) {
          return match[1] + phraseMap[core] + suffix;
        }
      }
      return null;
    }

    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
      acceptNode: function (node) {
        if (!node.parentElement) return NodeFilter.FILTER_REJECT;
        const tag = node.parentElement.tagName;
        if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'TEXTAREA' || tag === 'OPTION') {
          return NodeFilter.FILTER_REJECT;
        }
        if (node.parentElement.hasAttribute('data-i18n') || node.parentElement.hasAttribute('data-no-i18n')) {
          return NodeFilter.FILTER_REJECT;
        }
        const trimmed = (node.nodeValue || '').trim();
        if (!trimmed) return NodeFilter.FILTER_REJECT;
        return lookupPhrase(trimmed) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      }
    });

    const updates = [];
    let current;
    while ((current = walker.nextNode())) {
      updates.push(current);
    }
    updates.forEach(function (node) {
      const raw = node.nodeValue || '';
      const trimmed = raw.trim();
      const translated = lookupPhrase(trimmed);
      if (translated) {
        node.nodeValue = raw.replace(trimmed, translated);
      }
    });

    // 4. Update active language switcher buttons
    document.querySelectorAll('[data-lang-switch]').forEach(function (btn) {
      const isSelected = btn.getAttribute('data-lang-switch') === activeLang;
      btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
      btn.classList.toggle('is-active', isSelected);
    });
  }

  async function persistLanguage(lang) {
    try {
      localStorage.setItem(STORAGE_KEY, lang);
    } catch (e) {
      // ignore storage restrictions
    }
    try {
      await fetch('/set-language', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'application/json',
          'X-Requested-With': 'XMLHttpRequest',
          'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({ lang: lang })
      });
    } catch (e) {
      // keep client-side translation even if offline
    }
  }

  window.SmartGramSetLanguage = function (lang) {
    const normalized = lang === 'kn' ? 'kn' : 'en';
    window.SMARTGRAM_LANG = normalized;
    loadCatalog().then(function (data) {
      applyDictionary(normalized, data);
    });
    persistLanguage(normalized);
  };

  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('[data-lang-switch]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        const targetLang = btn.getAttribute('data-lang-switch');
        window.SmartGramSetLanguage(targetLang);
      });
    });

    const serverLang = window.SMARTGRAM_LANG || 'en';
    if (serverLang === 'kn') {
      loadCatalog().then(function (data) {
        applyDictionary('kn', data);
      });
    } else {
      document.querySelectorAll('[data-lang-switch]').forEach(function (btn) {
        const isSelected = btn.getAttribute('data-lang-switch') === serverLang;
        btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
        btn.classList.toggle('is-active', isSelected);
      });
    }
  });
})();
