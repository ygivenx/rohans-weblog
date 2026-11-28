(() => {
    const magazine = document.querySelector('article.dg-magazine');
    const content = document.querySelector('article .content');
    const root = magazine || content;
    if (!root) return;

    const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const el = (tag, cls, text) => {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text) node.textContent = text;
        return node;
    };

    /* ---- Weekly Art Plate full-canvas modal ---- */
    const buildArtLightbox = () => {
        const dialog = document.getElementById('dg-art-dialog');
        if (!dialog || typeof dialog.showModal !== 'function') return;

        document.querySelectorAll('[data-art-open]').forEach((btn) => {
            btn.addEventListener('click', () => {
                if (!dialog.open) dialog.showModal();
            });
        });

        dialog.querySelectorAll('[data-art-close]').forEach((btn) => {
            btn.addEventListener('click', () => dialog.close());
        });

        dialog.addEventListener('click', (ev) => {
            if (ev.target === dialog) dialog.close();
        });
    };

    /* ---- Ticker tape for legacy Markdown digests ---- */
    const buildTicker = () => {
        if (!content) return;
        const para = [...content.querySelectorAll(':scope > p')].find((p) => {
            const lead = p.firstElementChild;
            return lead?.tagName === 'STRONG' && /^Ticker\b/i.test(lead.textContent);
        });
        if (!para) return;

        const leadText = para.firstElementChild.textContent;
        const items = para.textContent
            .slice(leadText.length)
            .split('·')
            .map((s) => s.trim().replace(/\.$/, ''))
            .filter(Boolean);
        if (items.length < 3) return;

        const group = el('div', 'dg-ticker-group');
        for (let text of items) {
            const tick = el('span', 'dg-tick');
            const m = text.match(/\s*\(?([+\-−]\s?\d[\d.,]*(?:%|bp))\)?$/i);
            const chg = m ? m[1] : null;
            if (m) text = text.slice(0, m.index).trim();

            const sp = text.indexOf(' ');
            const name = sp === -1 ? text : text.slice(0, sp);
            const value = sp === -1 ? '' : text.slice(sp + 1);

            if (name) tick.append(el('span', 'dg-tick-name', name));
            if (value) tick.append(el('span', 'dg-tick-value', value));
            if (chg) {
                tick.append(
                    el('span', `dg-tick-chg ${chg[0] === '+' ? 'dg-up' : 'dg-down'}`, chg)
                );
            }
            group.append(tick);
        }

        const clone = group.cloneNode(true);
        clone.setAttribute('aria-hidden', 'true');

        const track = el('div', 'dg-ticker-track');
        track.append(group, clone);

        const viewport = el('div', 'dg-ticker-viewport');
        viewport.append(track);

        const wrap = el('div', 'dg-ticker');
        wrap.append(el('div', 'dg-ticker-label', leadText.replace(/:\s*$/, '')), viewport);
        para.replaceWith(wrap);

        const width = group.getBoundingClientRect().width;
        if (width > 0) {
            track.style.setProperty('--dg-ticker-duration', `${Math.max(12, Math.round(width / 55))}s`);
        }
    };

    /* ---- Reading progress bar ---- */
    const buildProgress = () => {
        if (reduce) return;
        const bar = el('div', 'dg-progress');
        bar.setAttribute('aria-hidden', 'true');
        document.body.append(bar);

        if (CSS.supports?.('animation-timeline: scroll()')) return;

        let queued = false;
        const paint = () => {
            queued = false;
            const max = document.documentElement.scrollHeight - innerHeight;
            const p = max > 0 ? Math.min(1, Math.max(0, scrollY / max)) : 0;
            bar.style.transform = `scaleX(${p})`;
        };
        const onScroll = () => {
            if (!queued) {
                queued = true;
                requestAnimationFrame(paint);
            }
        };
        addEventListener('scroll', onScroll, { passive: true });
        addEventListener('resize', onScroll, { passive: true });
        paint();
    };

    /* ---- Scroll reveal for elements below the fold ---- */
    const buildReveal = () => {
        if (reduce || !('IntersectionObserver' in window)) return;

        const targets = magazine
            ? [...magazine.querySelectorAll('.dg-story, .dg-inbox, .dg-throughline')]
            : [...content.children];

        const cutoff = innerHeight * 0.94;
        const below = targets.filter((node) => node.getBoundingClientRect().top >= cutoff);
        if (!below.length) return;

        const io = new IntersectionObserver(
            (entries) => {
                for (const entry of entries) {
                    if (entry.isIntersecting || entry.boundingClientRect.top < 0) {
                        entry.target.classList.add('dg-in');
                        io.unobserve(entry.target);
                    }
                }
            },
            { rootMargin: '0px 0px -6% 0px', threshold: 0.01 }
        );

        for (const node of below) {
            node.classList.add('dg-reveal');
            io.observe(node);
        }
    };

    /* ---- Smooth open/close for <details> ---- */
    const buildDetails = () => {
        if (reduce || !Element.prototype.animate) return;

        const anims = new WeakMap();
        root.addEventListener('click', (ev) => {
            const summary = ev.target.closest('summary');
            const details = summary?.parentElement;
            if (!details || details.tagName !== 'DETAILS' || !root.contains(details)) return;
            if (ev.target.closest('a')) return;

            ev.preventDefault();
            const prev = anims.get(details);
            const start = details.offsetHeight;
            const closing = details.open && !prev?.closing;

            prev?.anim.cancel();
            if (!closing) details.open = true;

            const end = closing ? summary.offsetHeight : details.offsetHeight;
            const anim = details.animate(
                { height: [`${start}px`, `${end}px`] },
                { duration: 300, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
            );
            const state = { anim, closing };
            anims.set(details, state);

            const cleanup = () => {
                if (anims.get(details) === state) anims.delete(details);
            };
            anim.oncancel = cleanup;
            anim.onfinish = () => {
                if (closing) details.open = false;
                cleanup();
            };
        });
    };

    buildArtLightbox();
    buildTicker();
    buildProgress();
    buildReveal();
    buildDetails();
})();
