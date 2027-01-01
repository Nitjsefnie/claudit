(function (global) {
  'use strict';

  // How many of `widths` fit into `avail`, charging `gap` between chips
  // and consuming `reserve` first. A chip that lands exactly on the
  // remaining room fits; one pixel over does not (`>`, never `>=` — a
  // `>=` here drops exact fits and leaves a dead margin every load).
  function fitCount(avail, widths, gap, reserve) {
    let used = reserve;
    let n = 0;
    for (let i = 0; i < widths.length; i++) {
      const step = (n > 0 ? gap : 0) + widths[i];
      if (used + step > avail) break;
      used += step;
      n++;
    }
    return n;
  }

  // One device pixel of slack: offsetWidth-style rounding is gone (the
  // reads below are fractional), but zoom and DPR rounding may still eat
  // a fraction — an underfill of 1px is invisible, a 1px overflow clips
  // a chip edge.
  const SLACK = 1;

  // Legacy reader: return the first prefix's fit beside All and the
  // reserves. Returns null for an absent or zero-width strip, else
  // 0..len. Current per-page packing and the one-chip floor live in
  // picker-pages.js; only legacy regression tests call this reader.
  // Chip widths come from the hidden measure row (.pp-measure), not the
  // real chips: the real strip renders only the fitted slice, so its own
  // widths would shrink the fit to itself — a resize wider could never
  // grow the page back.
  // The pager reserve is the RENDERED pager's nav buttons + count, jump
  // excluded. The jump is reserved from the measure row's replica
  // whenever the replica exists (a project is selected): if the reserve
  // swung with whether the current page shows the selected project, the
  // fit would oscillate between jump-shown and jump-hidden states.
  // Fractional width — offsetWidth rounds per element and the rounding
  // drift accumulates into a few px of overflow across a whole strip.
  // In the strip's own lengths, whatever zoom the page is under.
  const widthIn = (strip) => (el) => el ? el.getBoundingClientRect().width / (strip.currentCSSZoom || 1) : 0;

  function computeFit(strip) {
    if (!strip || !strip.clientWidth) return null;
    const widthOf = widthIn(strip);
    const cs = window.getComputedStyle(strip);
    const padL = parseFloat(cs.paddingLeft) || 0;
    const padR = parseFloat(cs.paddingRight) || 0;
    const gap = parseFloat(cs.columnGap) || 0;
    const inner = strip.clientWidth - padL - padR - SLACK;

    const layer = strip.querySelector('.pp-measure');
    const widths = layer
      ? Array.from(layer.querySelectorAll('.pp-proj')).map(widthOf)
      : [];
    const len = widths.length;
    const jumpEl = layer ? layer.querySelector('.pp-jump') : null;
    const jumpW = jumpEl ? widthOf(jumpEl) + gap : 0;

    const allChip = strip.querySelector('.pp-all');
    const allW = allChip ? widthOf(allChip) : 0;

    const room0 = Math.max(0, inner - allW - gap);
    if (fitCount(room0, widths, gap, 0) >= len) return len;

    const pager = strip.querySelector('.pp-pager');
    let core = 0;
    if (pager) {
      pager.querySelectorAll('.pp-nav, .pp-count').forEach(el => { core += widthOf(el); });
      core += 2 * gap;
    }
    return fitCount(room0, widths, gap, core + jumpW);
  }

  global.pickerFit = { fitCount, computeFit, widthIn };
})(typeof window !== 'undefined' ? window : globalThis);
