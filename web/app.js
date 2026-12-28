(() => {
  'use strict';

  // --- Hero live specimen ---
  const MASK_RE = /[\u2588-\u258F\u25A0\u2217*]/g;
  const heroProof = document.getElementById('hero-proof');
  const heroDomBadge = document.getElementById('hero-dom-badge');

  function updateHeroBadge() {
    const masks = (heroProof.value.match(MASK_RE) || []).length;
    heroDomBadge.textContent = `${masks} masks in DOM`;
  }
  heroProof.addEventListener('input', updateHeroBadge);
  updateHeroBadge();

  function wireSegmentedGroup(buttons, attrName, onSelect) {
    const list = [...buttons];
    list.forEach((btn, idx) => {
      btn.addEventListener('click', () => {
        list.forEach((b) => {
          const active = b === btn;
          b.classList.toggle('active', active);
          b.setAttribute(attrName, String(active));
          b.tabIndex = active ? 0 : -1;
        });
        onSelect(btn);
      });
      btn.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          e.preventDefault();
          const dir = e.key === 'ArrowLeft' ? 1 : -1; // RTL direction
          const next = list[(idx + dir + list.length) % list.length];
          next.click();
          next.focus();
        }
      });
    });
  }

  wireSegmentedGroup(document.querySelectorAll('[data-hero-font]'), 'aria-checked', (btn) => {
    heroProof.classList.toggle('plain', btn.dataset.heroFont === 'plain');
  });

  document.querySelectorAll('[data-hero-pal]').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-hero-pal]').forEach((b) => {
        b.classList.remove('active');
        b.setAttribute('aria-pressed', 'false');
      });
      btn.classList.add('active');
      btn.setAttribute('aria-pressed', 'true');
      heroProof.classList.remove('pal-ink', 'pal-dark', 'pal-mist', 'pal-crimson');
      heroProof.classList.add(btn.dataset.heroPal);
    });
  });

  // --- Section 01: Interactive flip cards ---
  document.querySelectorAll('.flip-chips').forEach((group) => {
    const target = document.getElementById(group.dataset.flipTarget);
    group.querySelectorAll('.chip').forEach((chip) => {
      chip.addEventListener('click', () => {
        group.querySelectorAll('.chip').forEach((c) => c.classList.remove('active'));
        chip.classList.add('active');
        target.textContent = chip.dataset.val;
      });
    });
  });

  // --- Section 02: Playground ---
  const pgSec = document.getElementById('playground');
  const pgText = document.getElementById('pg-textarea');
  const defaultPgText = pgText.value;
  const cmpAfaf = document.getElementById('cmp-afaf');
  const cmpPlain = document.getElementById('cmp-plain');
  const sceneWrap = document.getElementById('scene-wrap');
  const pgSize = document.getElementById('pg-size');

  const scenes = {
    editor: document.getElementById('scene-editor'),
    compare: document.getElementById('scene-compare'),
    feed: document.getElementById('scene-feed'),
  };

  function syncText(val, source) {
    if (source !== pgText) pgText.value = val;
    if (source !== cmpAfaf) cmpAfaf.value = val;
    if (source !== cmpPlain) cmpPlain.value = val;
  }
  syncText(pgText.value, null);

  pgText.addEventListener('input', () => syncText(pgText.value, pgText));
  cmpAfaf.addEventListener('input', () => syncText(cmpAfaf.value, cmpAfaf));
  cmpPlain.addEventListener('input', () => syncText(cmpPlain.value, cmpPlain));

  // Synchronized diff-style scrolling between side-by-side comparison panes
  let scrollDriver = null;
  let scrollResetRaf = 0;
  function syncCompareScroll(from, to) {
    if (scrollDriver && scrollDriver !== from) return;
    scrollDriver = from;
    const maxFrom = from.scrollHeight - from.clientHeight;
    const maxTo = to.scrollHeight - to.clientHeight;
    to.scrollTop = maxFrom > 0 && maxTo > 0 ? (from.scrollTop / maxFrom) * maxTo : from.scrollTop;
    cancelAnimationFrame(scrollResetRaf);
    scrollResetRaf = requestAnimationFrame(() => {
      scrollResetRaf = requestAnimationFrame(() => {
        scrollDriver = null;
      });
    });
  }
  for (const [from, to] of [[cmpAfaf, cmpPlain], [cmpPlain, cmpAfaf]]) {
    from.addEventListener('wheel', () => { scrollDriver = from; }, { passive: true });
    from.addEventListener('touchstart', () => { scrollDriver = from; }, { passive: true });
    from.addEventListener('pointerdown', () => { scrollDriver = from; }, { passive: true });
    from.addEventListener('scroll', () => syncCompareScroll(from, to), { passive: true });
  }

  wireSegmentedGroup(document.querySelectorAll('[data-scene]'), 'aria-selected', (btn) => {
    Object.entries(scenes).forEach(([name, el]) => {
      el.classList.toggle('hidden', name !== btn.dataset.scene);
    });
  });

  const pgTargets = document.querySelectorAll('.pg-target');
  const allModes = ['mode-default', 'mode-strict', 'mode-stars', 'mode-hint', 'mode-stars-hint', 'mode-reveal'];
  wireSegmentedGroup(document.querySelectorAll('[data-mode]'), 'aria-checked', (btn) => {
    const mode = btn.dataset.mode;
    pgTargets.forEach((el) => {
      el.classList.remove(...allModes);
      el.classList.add(mode);
    });
  });

  const allPals = ['pal-ink', 'pal-dark', 'pal-mist', 'pal-crimson'];
  document.querySelectorAll('[data-pal]').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-pal]').forEach((b) => {
        b.classList.remove('active');
        b.setAttribute('aria-pressed', 'false');
      });
      btn.classList.add('active');
      btn.setAttribute('aria-pressed', 'true');
      const pal = btn.dataset.pal;
      pgTargets.forEach((el) => {
        el.classList.remove(...allPals);
        el.classList.add(pal);
      });
      sceneWrap.classList.toggle('dark-surface', pal === 'pal-dark');
    });
  });

  pgSize.addEventListener('input', () => {
    pgSec.dataset.sz = pgSize.value;
  });

  document.getElementById('btn-reset-pg').addEventListener('click', () => {
    syncText(defaultPgText, null);
    pgText.focus();
  });

  // --- Copy CSS button ---
  const copyBtn = document.getElementById('copy-css');
  const copyLabel = copyBtn.querySelector('span') || copyBtn;
  const cssSnippet = document.getElementById('css-snippet');
  copyBtn.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(cssSnippet.textContent);
      copyLabel.textContent = 'تم النسخ';
      setTimeout(() => { copyLabel.textContent = 'نسخ'; }, 1600);
    } catch {
      copyLabel.textContent = 'انسخ يدويًا';
    }
  });
})();
