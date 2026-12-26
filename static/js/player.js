(() => {
    'use strict';

    const C = window.NexusCore;
    const { state, el, prefs, savePrefs, saveResume, fmtNum, fmtBytes, fmtTime, mediaUrl, relUrl, showToast, fetchJson, inPlayer, FILMSTRIP_RADIUS, DECODED_POOL_MAX, MIX_MODES } = C;

    // === Ambilight ===
    const colorCanvas = document.createElement('canvas');
    const colorCtx = colorCanvas.getContext('2d', { willReadFrequently: true });
    colorCanvas.width = 16;
    colorCanvas.height = 16;
    let ambilightTimer = null;

    function extractAmbilight(mediaEl) {
        if (!prefs.ambilight || !mediaEl) return;
        if (mediaEl.tagName === 'IMG' && (!mediaEl.complete || mediaEl.naturalWidth === 0)) return;
        if (mediaEl.tagName === 'VIDEO' && mediaEl.videoWidth === 0) return;
        try {
            colorCtx.drawImage(mediaEl, 0, 0, 16, 16);
            const data = colorCtx.getImageData(0, 0, 16, 16).data;
            let r = 0, g = 0, b = 0, n = 0;
            for (let i = 0; i < data.length; i += 4) {
                const lum = data[i] + data[i + 1] + data[i + 2];
                if (lum > 45 && lum < 730) { r += data[i]; g += data[i + 1]; b += data[i + 2]; n++; }
            }
            if (n > 0) {
                r = Math.min(255, Math.round((r / n) * 1.35));
                g = Math.min(255, Math.round((g / n) * 1.35));
                b = Math.min(255, Math.round((b / n) * 1.35));
            } else { r = 35; g = 30; b = 45; }
            el.ambilight.style.background = `radial-gradient(circle at 50% 48%, rgba(${r},${g},${b},0.8) 0%, rgba(${Math.max(0, r - 45)},${Math.max(0, g - 45)},${Math.max(0, b - 45)},0.32) 55%, transparent 100%)`;
        } catch {}
    }

    function applyMediaFit(mediaEl) {
        if (!mediaEl) return;
        const mode = prefs.fitMode || 'contain';
        el.playerScreen.classList.toggle('cover-fit', mode === 'cover');
        if (mode !== 'smart') {
            mediaEl.classList.remove('fit-cover');
            return;
        }
        const mw = mediaEl.tagName === 'VIDEO' ? mediaEl.videoWidth : mediaEl.naturalWidth;
        const mh = mediaEl.tagName === 'VIDEO' ? mediaEl.videoHeight : mediaEl.naturalHeight;
        if (!mw || !mh || !window.innerHeight) {
            mediaEl.classList.remove('fit-cover');
            return;
        }
        const ma = mw / mh;
        const va = window.innerWidth / window.innerHeight;
        const ratio = Math.max(ma / va, va / ma);
        // Only fill screen when proportions are close enough (<= 1.4x) so portraits/comics are never cropped.
        mediaEl.classList.toggle('fit-cover', ratio <= 1.4);
    }

    function applyFitToActive() {
        const mode = prefs.fitMode || 'contain';
        el.playerScreen.classList.toggle('cover-fit', mode === 'cover');
        for (const node of [el.img1, el.img2, el.vid1, el.vid2]) {
            if (node.classList.contains('active')) applyMediaFit(node);
            else node.classList.remove('fit-cover');
        }
    }

    function cycleFitMode() {
        const order = ['contain', 'smart', 'cover'];
        const labels = {
            contain: 'Вписывание: целиком (contain)',
            smart: 'Вписывание: умный (auto-fit)',
            cover: 'Вписывание: весь экран (cover)',
        };
        const next = order[(order.indexOf(prefs.fitMode || 'contain') + 1) % order.length];
        prefs.fitMode = next;
        savePrefs();
        if (el.fxFitMode) el.fxFitMode.value = next;
        applyFitToActive();
        showToast(labels[next]);
    }

    function toggleQuickZoom() {
        if (!inPlayer() || state.readerMode) return;
        if (pz.zoom > 1.05 || pz.cx !== 0 || pz.cy !== 0) resetPanZoom();
        else { pz.zoom = 2.2; applyPanZoom(); }
    }

    function stepHistoryBack() {
        if (!inPlayer() || state.readerMode) return false;
        while (state.visitHistory.length > 0) {
            const prevIdx = state.visitHistory.pop();
            if (prevIdx >= 0 && prevIdx < state.items.length && prevIdx !== state.currentIdx) {
                if (!state.uiForcedHidden) flashIcon('↩');
                playMedia(prevIdx, { skipHistory: true });
                return true;
            }
        }
        return false;
    }

    function startAmbilight(mediaEl) {
        clearInterval(ambilightTimer);
        if (!prefs.ambilight || state.readerMode) return;
        if (mediaEl.tagName === 'IMG') extractAmbilight(mediaEl);
        else {
            extractAmbilight(mediaEl);
            ambilightTimer = setInterval(() => {
                if (inPlayer() && !state.readerMode && !mediaEl.paused) extractAmbilight(mediaEl);
            }, 650);
        }
    }

    // === Частицы bokeh ===
    const pCtx = el.pCanvas.getContext('2d');
    const particles = [];
    let particleRaf = null;
    function resizeCanvases() {
        const w = window.innerWidth;
        const h = window.innerHeight;
        el.pCanvas.width = w;
        el.pCanvas.height = h;
        el.vizCanvas.width = w;
        el.vizCanvas.height = 120;
        if (!particles.length) {
            for (let i = 0; i < 26; i++) {
                particles.push({
                    x: Math.random() * w, y: Math.random() * h,
                    r: Math.random() * 5 + 2,
                    dx: (Math.random() - 0.5) * 0.32, dy: (Math.random() - 0.5) * 0.32,
                    a: Math.random() * 0.25 + 0.08,
                });
            }
        }
    }
    function tickParticles() {
        particleRaf = null;
        if (!inPlayer() || state.readerMode || !prefs.particles) {
            pCtx.clearRect(0, 0, el.pCanvas.width, el.pCanvas.height);
            return;
        }
        const w = el.pCanvas.width, h = el.pCanvas.height;
        pCtx.clearRect(0, 0, w, h);
        for (const p of particles) {
            p.x += p.dx; p.y += p.dy;
            if (p.x < -10) p.x = w + 10; else if (p.x > w + 10) p.x = -10;
            if (p.y < -10) p.y = h + 10; else if (p.y > h + 10) p.y = -10;
            pCtx.beginPath();
            pCtx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
            pCtx.fillStyle = `rgba(255,255,255,${p.a})`;
            pCtx.fill();
        }
        particleRaf = requestAnimationFrame(tickParticles);
    }
    function ensureParticles() {
        if (inPlayer() && !state.readerMode && prefs.particles && !particleRaf) tickParticles();
        else if (!prefs.particles || state.readerMode) pCtx.clearRect(0, 0, el.pCanvas.width, el.pCanvas.height);
    }

    // === Web Audio API эквалайзер ===
    let audioCtx = null, audioAnalyser = null, audioConnected = false, vizData = null, vizRaf = null;
    const vizCtx = el.vizCanvas.getContext('2d');
    function initAudioVisualizer() {
        if (audioConnected || !el.bgAudio) return;
        try {
            const AC = window.AudioContext || window.webkitAudioContext;
            if (!AC) return;
            audioCtx = audioCtx || new AC();
            if (audioCtx.state === 'suspended') audioCtx.resume().catch(() => {});
            const src = audioCtx.createMediaElementSource(el.bgAudio);
            audioAnalyser = audioCtx.createAnalyser();
            audioAnalyser.fftSize = 128;
            audioAnalyser.smoothingTimeConstant = 0.82;
            src.connect(audioAnalyser);
            audioAnalyser.connect(audioCtx.destination);
            vizData = new Uint8Array(audioAnalyser.frequencyBinCount);
            audioConnected = true;
            ensureVizLoop();
        } catch {}
    }
    function tickViz() {
        vizRaf = null;
        if (!inPlayer() || state.readerMode || !prefs.viz || !audioAnalyser || el.bgAudio.paused) {
            vizCtx.clearRect(0, 0, el.vizCanvas.width, el.vizCanvas.height);
            return;
        }
        const w = el.vizCanvas.width, h = el.vizCanvas.height;
        audioAnalyser.getByteFrequencyData(vizData);
        vizCtx.clearRect(0, 0, w, h);
        const bars = vizData.length;
        const barW = Math.max(3, (w / bars) * 0.72);
        const step = w / bars;
        const grad = vizCtx.createLinearGradient(0, h, 0, 0);
        grad.addColorStop(0, 'rgba(255, 42, 109, 0.75)');
        grad.addColorStop(1, 'rgba(255, 160, 196, 0.15)');
        vizCtx.fillStyle = grad;
        for (let i = 0; i < bars; i++) {
            const bh = Math.max(2, (vizData[i] / 255) * (h - 14));
            vizCtx.fillRect(i * step + (step - barW) / 2, h - bh, barW, bh);
        }
        vizRaf = requestAnimationFrame(tickViz);
    }
    function ensureVizLoop() {
        if (inPlayer() && !state.readerMode && prefs.viz && audioAnalyser && !el.bgAudio.paused && !vizRaf) tickViz();
    }

    // === Pan & Zoom ===
    let pz = { dragging: false, sx: 0, sy: 0, cx: 0, cy: 0, zoom: 1 };
    let dragMoved = false;
    function clampPan() {
        if (pz.zoom <= 1) { pz.cx = 0; pz.cy = 0; return; }
        const maxX = Math.max(0, (window.innerWidth * (pz.zoom - 1)) / 2 + 80);
        const maxY = Math.max(0, (window.innerHeight * (pz.zoom - 1)) / 2 + 80);
        if (pz.cx > maxX) pz.cx = maxX;
        else if (pz.cx < -maxX) pz.cx = -maxX;
        if (pz.cy > maxY) pz.cy = maxY;
        else if (pz.cy < -maxY) pz.cy = -maxY;
    }

    function applyPanZoom() {
        clampPan();
        el.panZoom.style.transform = `translate(${pz.cx}px, ${pz.cy}px) scale(${pz.zoom})`;
        const zoomed = pz.zoom !== 1 || pz.cx !== 0 || pz.cy !== 0;
        el.btnResetCam.style.display = zoomed ? 'inline-flex' : 'none';
        document.querySelectorAll('.media-asset.active').forEach((a) => {
            a.style.animationPlayState = zoomed ? 'paused' : 'running';
        });
    }

    function zoomAtPoint(nextZoom, clientX, clientY) {
        const clamped = Math.min(8, Math.max(1, nextZoom));
        if (clamped === 1) { resetPanZoom(); return; }
        const oldZoom = pz.zoom;
        const dx = clientX - window.innerWidth / 2;
        const dy = clientY - window.innerHeight / 2;
        const scaleRatio = clamped / oldZoom;
        pz.cx = dx - (dx - pz.cx) * scaleRatio;
        pz.cy = dy - (dy - pz.cy) * scaleRatio;
        pz.zoom = clamped;
        applyPanZoom();
    }
    function resetPanZoom() {
        pz = { dragging: false, sx: 0, sy: 0, cx: 0, cy: 0, zoom: 1 };
        applyPanZoom();
    }

    // === Авто-скрытие UI ===
    let hideUiTimer = null;
    function resetImmersiveTimer() {
        if (!inPlayer() || state.uiForcedHidden || state.readerMode) return;
        document.body.style.cursor = 'default';
        el.playerScreen.classList.remove('hide-ui');
        clearTimeout(hideUiTimer);
        hideUiTimer = setTimeout(() => {
            if (inPlayer() && !state.readerMode && state.isPlaying && !el.fxPopover.classList.contains('open') && !state.infoHudOpen) {
                document.body.style.cursor = 'none';
                el.playerScreen.classList.add('hide-ui');
            }
        }, 2600);
    }

    function flashIcon(icon) {
        el.actionFlash.textContent = icon;
        el.actionFlash.classList.add('show');
        clearTimeout(flashIcon._t);
        flashIcon._t = setTimeout(() => el.actionFlash.classList.remove('show'), 360);
    }

    // === GPU-прогресс слайдшоу (Web Animations API — 0 forced layout reflow!) ===
    let slideProgAnim = null;
    function resetSlideProgressBar(runMs) {
        const bar = el.slideProgressFill;
        if (!bar) return;
        if (slideProgAnim) {
            slideProgAnim.cancel();
            slideProgAnim = null;
        }
        bar.style.transform = 'scaleX(0)';
        if (runMs > 0 && typeof bar.animate === 'function') {
            slideProgAnim = bar.animate(
                [{ transform: 'scaleX(0)' }, { transform: 'scaleX(1)' }],
                { duration: runMs, easing: 'linear', fill: 'forwards' },
            );
        }
    }

    // === Плавное приглушение фоновой музыки во время видео со звуком (audio ducking) ===
    let duckRaf = null;
    function setBgAudioDuck(ducked) {
        const targetBase = Math.max(0, Math.min(1, prefs.bgVol / 100));
        const activeVid = currentVideoEl();
        const isMuted = activeVid ? activeVid.muted : el.vid1.muted;
        const shouldDuck = !!(ducked && prefs.audioDuck && !isMuted);
        const target = shouldDuck ? targetBase * 0.14 : targetBase;
        if (duckRaf) cancelAnimationFrame(duckRaf);
        const startVol = el.bgAudio.volume;
        if (Math.abs(target - startVol) < 0.01) {
            el.bgAudio.volume = target;
            return;
        }
        const t0 = performance.now();
        const dur = shouldDuck ? 220 : 420;
        const step = (now) => {
            const p = Math.min(1, (now - t0) / dur);
            el.bgAudio.volume = Math.max(0, Math.min(1, startVol + (target - startVol) * p));
            if (p < 1) duckRaf = requestAnimationFrame(step);
            else duckRaf = null;
        };
        duckRaf = requestAnimationFrame(step);
    }

    // === Инкрементальный Filmstrip ===
    let filmstripRange = { start: -1, end: -1, scope: '', len: -1, ref: null };
    function makeFilmstripImg(i) {
        const it = state.items[i];
        const prev = i > 0 ? state.items[i - 1] : null;
        const isChapter = !!(prev && it.gk && it.gk !== prev.gk);
        const img = document.createElement('img');
        img.className = 'filmstrip-item' + (isChapter ? ' chapter-start' : '') + (i === state.currentIdx ? ' active' : '');
        img.dataset.idx = String(i);
        img.loading = 'lazy';
        img.decoding = 'async';
        img.src = mediaUrl(it, '/media/thumbnail');
        const seriesPart = it.gl ? ` · ${it.gl}${it.gp && it.gt ? ` (${it.gp}/${it.gt})` : ''}` : '';
        img.title = `${it.name}${seriesPart}`;
        img.onclick = (e) => { e.stopPropagation(); playMedia(i); };
        return img;
    }
    function renderFilmstrip(instantScroll = false) {
        const total = state.items.length;
        if (!total || state.readerMode) {
            el.filmstrip.innerHTML = '';
            filmstripRange = { start: -1, end: -1, scope: '', len: 0, ref: null };
            return;
        }
        const wantStart = Math.max(0, state.currentIdx - FILMSTRIP_RADIUS);
        const wantEnd = Math.min(total - 1, state.currentIdx + FILMSTRIP_RADIUS);
        const canSlide =
            filmstripRange.ref === state.items &&
            filmstripRange.scope === state.scope &&
            filmstripRange.len === total &&
            wantStart <= filmstripRange.end &&
            wantEnd >= filmstripRange.start;

        if (!canSlide) {
            const frag = document.createDocumentFragment();
            let activeImg = null;
            for (let i = wantStart; i <= wantEnd; i++) {
                const img = makeFilmstripImg(i);
                if (i === state.currentIdx) activeImg = img;
                frag.appendChild(img);
            }
            el.filmstrip.innerHTML = '';
            el.filmstrip.appendChild(frag);
            filmstripRange = { start: wantStart, end: wantEnd, scope: state.scope, len: total, ref: state.items };
            if (activeImg) activeImg.scrollIntoView({ behavior: 'auto', block: 'nearest', inline: 'center' });
            return;
        }
        while (filmstripRange.start < wantStart && el.filmstrip.firstChild) {
            el.filmstrip.removeChild(el.filmstrip.firstChild);
            filmstripRange.start++;
        }
        while (filmstripRange.end > wantEnd && el.filmstrip.lastChild) {
            el.filmstrip.removeChild(el.filmstrip.lastChild);
            filmstripRange.end--;
        }
        while (filmstripRange.start > wantStart) {
            filmstripRange.start--;
            el.filmstrip.insertBefore(makeFilmstripImg(filmstripRange.start), el.filmstrip.firstChild);
        }
        while (filmstripRange.end < wantEnd) {
            filmstripRange.end++;
            el.filmstrip.appendChild(makeFilmstripImg(filmstripRange.end));
        }
        const prevAct = el.filmstrip.querySelector('.filmstrip-item.active');
        if (prevAct) prevAct.classList.remove('active');
        const newAct = el.filmstrip.querySelector(`.filmstrip-item[data-idx="${state.currentIdx}"]`);
        if (newAct) {
            newAct.classList.add('active');
            newAct.scrollIntoView({ behavior: instantScroll ? 'auto' : 'smooth', block: 'nearest', inline: 'center' });
        }
    }

    // === DecodedImagePool (0 мс переключения) ===
    const decodedPool = new Map();
    const poolKey = (item) => `${state.scope}:${item.rel}`;
    function ensureDecoded(item) {
        if (!item || item.kind === 'video') return null;
        const k = poolKey(item);
        const existing = decodedPool.get(k);
        if (existing) {
            decodedPool.delete(k);
            decodedPool.set(k, existing);
            return existing;
        }
        const url = mediaUrl(item, '/media/stream');
        const im = new Image();
        im.decoding = 'async';
        const rec = { img: im, ready: false, failed: false, url, promise: null };
        im.src = url;
        rec.promise = (typeof im.decode === 'function' ? im.decode() : new Promise((res, rej) => {
            im.onload = res; im.onerror = rej;
        })).then(() => { rec.ready = true; }).catch(() => {
            if (im.complete && im.naturalWidth > 0) rec.ready = true;
            else rec.failed = true;
        });
        decodedPool.set(k, rec);
        while (decodedPool.size > DECODED_POOL_MAX) {
            const oldestKey = decodedPool.keys().next().value;
            const oldest = decodedPool.get(oldestKey);
            if (oldest && oldest.img) oldest.img.src = '';
            decodedPool.delete(oldestKey);
        }
        return rec;
    }

    function ensureShuffleQueue(curIdx) {
        const len = state.items.length;
        if (len < 2) { state.shuffleQueue = []; return; }
        state.shuffleQueue = state.shuffleQueue.filter((i) => i >= 0 && i < len && i !== curIdx);
        const targetLen = Math.min(6, len - 1);
        let tries = 0;
        while (state.shuffleQueue.length < targetLen && tries < 40) {
            tries++;
            const cand = Math.floor(Math.random() * len);
            if (cand === curIdx) continue;
            if (len > targetLen + 2 && state.shuffleQueue.includes(cand)) continue;
            state.shuffleQueue.push(cand);
        }
    }

    let prefetchDebounceTimer = null;
    function schedulePlayerPrefetch(rels) {
        clearTimeout(prefetchDebounceTimer);
        if (!rels.length) return;
        prefetchDebounceTimer = setTimeout(() => {
            prefetchDebounceTimer = null;
            fetch('/api/prefetch_thumbs', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ scope: state.scope, rels, priority: true }),
            }).catch(() => {});
        }, 140);
    }

    function preloadAround(idx, lightOnly = false) {
        const len = state.items.length;
        if (len < 2) return;
        let targets;
        if (lightOnly) {
            targets = state.lastDir < 0
                ? [(idx - 1 + len) % len]
                : [(idx + 1) % len];
        } else if (prefs.shuffleNext) {
            ensureShuffleQueue(idx);
            targets = [...state.shuffleQueue, (idx + 1) % len, (idx - 1 + len) % len];
        } else {
            const offsets = state.lastDir < 0 ? [-1, -2, -3, -4, -5, -6, 1] : [1, 2, 3, 4, 5, 6, -1];
            targets = offsets.map((off) => (idx + off + len) % len);
        }
        const seen = new Set();
        const thumbSlice = [];
        let vidPreloaded = false;
        for (const ti of targets) {
            if (seen.has(ti)) continue;
            seen.add(ti);
            const c = state.items[ti];
            if (!c) continue;
            if (c.kind === 'video') {
                if (!lightOnly && !vidPreloaded) {
                    vidPreloaded = true;
                    const inactive = state.activeVidBuf === 1 ? el.vid2 : el.vid1;
                    if (inactive.getAttribute('data-rel') !== c.rel) {
                        inactive.setAttribute('data-rel', c.rel);
                        inactive.src = mediaUrl(c, '/media/stream');
                    }
                }
            } else {
                ensureDecoded(c);
            }
            if (c.ext !== '.avif') thumbSlice.push(c);
        }
        if (!lightOnly && thumbSlice.length) {
            schedulePlayerPrefetch(thumbSlice.map((x) => x.rel));
        }
    }

    function updateFavButtonUI() {
        const item = state.items[state.currentIdx];
        const isFav = !!(item && item.fav);
        el.btnFav.textContent = isFav ? '❤ В избранном' : '🤍 Избранное';
        el.btnFav.style.borderColor = isFav ? 'var(--accent)' : 'var(--border)';
        el.btnFav.style.background = isFav ? 'rgba(255,42,109,0.22)' : 'rgba(255,255,255,0.06)';
    }

    function updatePlayUI() {
        if (state.isPlaying) {
            el.btnTogglePlay.textContent = '⏸ Пауза';
            el.btnTogglePlay.classList.add('btn-primary');
            el.pauseBadge.classList.remove('show');
            resetImmersiveTimer();
        } else {
            el.btnTogglePlay.textContent = '▶ Пуск';
            el.btnTogglePlay.classList.remove('btn-primary');
            el.pauseBadge.classList.add('show');
            resetSlideProgressBar(0);
            clearTimeout(hideUiTimer);
            document.body.style.cursor = 'default';
            if (!state.uiForcedHidden) el.playerScreen.classList.remove('hide-ui');
        }
    }

    function updateNowPlaying() {
        const it = state.items[state.currentIdx];
        if (!it) return;
        el.nowName.textContent = it.name;
        el.nowName.title = it.name;
        el.nowIndex.textContent = `${fmtNum(state.currentIdx + 1)} / ${fmtNum(state.items.length)}`;
        el.nowSize.textContent = `· ${fmtBytes(it.size)}`;
        if (it.gk && it.gl) {
            el.nowSeries.style.display = 'inline-block';
            const posPart = (it.gp && it.gt) ? ` · ${it.gp}/${it.gt}` : '';
            el.nowSeries.textContent = `${it.gl}${posPart}`;
        } else {
            el.nowSeries.style.display = 'none';
        }
        if (it.folder && (!it.gk || !it.gk.startsWith('dir:'))) {
            el.nowFolder.style.display = 'inline-block';
            el.nowFolder.textContent = it.folder;
            el.nowFolder.title = it.folder;
        } else {
            el.nowFolder.style.display = 'none';
        }
        updateFavButtonUI();
        if (state.infoHudOpen) refreshInfoHud();
    }

    function currentVideoEl() {
        if (el.vid1.classList.contains('active')) return el.vid1;
        if (el.vid2.classList.contains('active')) return el.vid2;
        return null;
    }

    function clearKbClasses(node) {
        node.classList.remove('kb-0', 'kb-1', 'kb-2', 'kb-3');
    }

    function startPlay(idx, autoPlay = true) {
        if (!state.items.length) return;
        state.uiForcedHidden = false;
        exitReaderMode(true);
        el.galleryScreen.classList.remove('active');
        el.playerScreen.classList.add('active');
        initAudioVisualizer();
        if (state.bgPlaylist.length > 0 && el.bgAudio.paused && prefs.bgVol > 0) {
            el.bgAudio.play().then(ensureVizLoop).catch(() => {});
        }
        state.isPlaying = autoPlay;
        updatePlayUI();
        ensureParticles();
        playMedia(idx, { skipHistory: true });
    }

    function releaseScrubVideo() {
        if (!el.scrubVideo) return;
        el.scrubPreview.style.display = 'none';
        if (el.scrubVideo.getAttribute('src') || el.scrubVideo.getAttribute('data-src')) {
            el.scrubVideo.pause();
            el.scrubVideo.removeAttribute('src');
            el.scrubVideo.removeAttribute('data-src');
            el.scrubVideo.load();
        }
    }

    function applyTransitionClass() {
        el.playerScreen.classList.toggle('tx-instant', prefs.transition === 'instant');
        el.playerScreen.classList.toggle('tx-slide', prefs.transition === 'slide');
    }

    function closePlayer() {
        exitReaderMode(true);
        state.infoHudOpen = false;
        el.infoHud.style.display = 'none';
        el.playerScreen.classList.remove('active', 'fast-flip', 'zen-ui', 'hide-ui');
        el.galleryScreen.classList.add('active');
        el.fxPopover.classList.remove('open');
        el.vid1.pause();
        el.vid2.pause();
        releaseScrubVideo();
        el.bgAudio.pause();
        setBgAudioDuck(false);
        clearTimeout(state.slideTimer);
        clearTimeout(state.fastFlipTimer);
        clearTimeout(state.settleTimer);
        clearTimeout(prefetchDebounceTimer);
        clearTimeout(mediaClickTimer);
        clearInterval(ambilightTimer);
        clearTimeout(hideUiTimer);
        resetSlideProgressBar(0);
        document.body.style.cursor = 'default';
        if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
        resetPanZoom();
        window.NexusGallery.updateResumePill();
    }

    function nextIndexFrom(cur, delta) {
        if (state.items.length <= 1) return 0;
        if (prefs.shuffleNext && delta > 0) {
            ensureShuffleQueue(cur);
            if (state.shuffleQueue.length > 0) {
                const next = state.shuffleQueue.shift();
                ensureShuffleQueue(next);
                return next;
            }
            let r = Math.floor(Math.random() * state.items.length);
            if (r === cur) r = (r + 1) % state.items.length;
            return r;
        }
        return (cur + delta + state.items.length) % state.items.length;
    }

    function stepMedia(delta, opts = {}) {
        if (!state.items.length) return;
        state.lastDir = delta < 0 ? -1 : 1;
        if (delta < 0 && prefs.shuffleNext && state.visitHistory.length > 0) {
            const prevIdx = state.visitHistory.pop();
            if (prevIdx >= 0 && prevIdx < state.items.length) {
                if (!opts.quiet && !state.uiForcedHidden) flashIcon('⏮');
                playMedia(prevIdx, { skipHistory: true });
                return;
            }
        }
        if (!opts.quiet && !state.uiForcedHidden) flashIcon(delta < 0 ? '⏮' : '⏭');
        playMedia(nextIndexFrom(state.currentIdx, delta));
    }

    function applyJumpTarget(ni, label, total) {
        if (state.readerMode) {
            state.currentIdx = ni;
            updateNowPlaying();
            saveResume(state.items[ni], el.sortSel.value, state.activeGroupKey);
            buildReaderPages();
        } else {
            playMedia(ni);
        }
        if (label) showToast(`Серия: ${label} (${total} шт.)`);
    }

    function jumpGroup(delta) {
        const len = state.items.length;
        if (len < 2) return;
        const curKey = (state.items[state.currentIdx] && state.items[state.currentIdx].gk) || `__s:${state.currentIdx}`;
        const idx = state.currentIdx;
        if (delta > 0) {
            for (let step = 1; step < len; step++) {
                const ni = (idx + step) % len;
                const it = state.items[ni];
                if (it && it.gk && it.gk !== curKey) {
                    applyJumpTarget(ni, it.gl, it.gt);
                    return;
                }
            }
        } else {
            let i = idx;
            while (i > 0 && state.items[i - 1] && state.items[i - 1].gk === curKey) i--;
            if (i !== idx) {
                applyJumpTarget(i, '', 0);
                return;
            }
            for (let step = 1; step < len; step++) {
                const ni = (i - step + len) % len;
                const it = state.items[ni];
                if (it && it.gk && it.gk !== curKey) {
                    let start = ni;
                    while (start > 0 && state.items[start - 1] && state.items[start - 1].gk === it.gk) start--;
                    applyJumpTarget(start, it.gl, it.gt);
                    return;
                }
            }
        }
        stepMedia(delta);
    }

    function reshuffleMix() {
        if (!MIX_MODES.has(el.sortSel.value)) {
            el.sortSel.value = 'series_mix';
            el.playerSortSel.value = 'series_mix';
            prefs.sort = 'series_mix';
            savePrefs();
        }
        state.mixSeed = Math.floor(Math.random() * 1_000_000_000);
        state.visitHistory = [];
        const labels = {
            series_mix: 'Случайные серии',
            series_only: 'Только серии',
            smart_semi: 'Полурандом (умный)',
            time_burst: 'Сессии по времени',
            folder_mix: 'Микс по папкам',
            random: 'Случайный порядок',
        };
        showToast(`🔀 Перемешано: ${labels[el.sortSel.value] || el.sortSel.value}`);
        window.NexusGallery.loadPlaylist({ startAtZero: inPlayer() });
    }

    async function jumpRandom() {
        if (!state.items.length) return;
        if (!inPlayer() && state.fullLoadPromise) {
            try { await state.fullLoadPromise; } catch {}
        }
        const r = Math.floor(Math.random() * state.items.length);
        if (inPlayer()) { flashIcon('🎲'); playMedia(r); }
        else startPlay(r, true);
    }

    function playMedia(idx, opts = {}) {
        if (!state.items.length) return;
        if (idx < 0) idx = state.items.length - 1;
        if (idx >= state.items.length) idx = 0;

        if (!opts.skipHistory && state.currentIdx !== idx && state.items[state.currentIdx]) {
            state.visitHistory.push(state.currentIdx);
            if (state.visitHistory.length > 300) state.visitHistory.shift();
        }

        const now = performance.now();
        const isFastFlip = (now - state.lastFlipAt) < 260;
        state.lastFlipAt = now;
        if (isFastFlip) {
            el.playerScreen.classList.add('fast-flip');
            clearTimeout(state.fastFlipTimer);
            state.fastFlipTimer = setTimeout(() => el.playerScreen.classList.remove('fast-flip'), 220);
        } else {
            el.playerScreen.classList.remove('fast-flip');
        }

        const myToken = ++state.playToken;
        state.currentIdx = idx;
        clearTimeout(state.slideTimer);
        clearTimeout(state.settleTimer);
        clearInterval(ambilightTimer);
        resetSlideProgressBar(0);
        resetPanZoom();
        updateNowPlaying();
        renderFilmstrip(isFastFlip);

        const item = state.items[idx];
        saveResume(item, el.sortSel.value, state.activeGroupKey);
        const url = mediaUrl(item, '/media/stream');
        preloadAround(idx, isFastFlip);

        if (item.kind === 'video') {
            el.img1.classList.remove('active'); clearKbClasses(el.img1);
            el.img2.classList.remove('active'); clearKbClasses(el.img2);
            const curVid = state.activeVidBuf === 1 ? el.vid1 : el.vid2;
            const nextVid = state.activeVidBuf === 1 ? el.vid2 : el.vid1;
            el.vidControls.style.display = 'flex';
            el.filmstrip.classList.add('has-vid');
            releaseScrubVideo();
            nextVid.loop = !!prefs.loopVid;
            nextVid.playbackRate = Number(prefs.vidSpeed || 1);
            nextVid.muted = curVid.muted;
            nextVid.volume = prefs.vidVol / 100;
            if (nextVid.getAttribute('data-rel') !== item.rel) {
                nextVid.setAttribute('data-rel', item.rel);
                nextVid.src = url;
            }
            nextVid.currentTime = 0;
            nextVid.classList.add('active');
            applyMediaFit(nextVid);
            nextVid.onloadeddata = () => {
                if (myToken === state.playToken && nextVid.classList.contains('active')) {
                    applyMediaFit(nextVid);
                    if (!isFastFlip) startAmbilight(nextVid);
                }
            };
            nextVid.onerror = () => {
                if (myToken === state.playToken && nextVid.classList.contains('active')) {
                    showToast(`Не удалось воспроизвести видео: ${item.name}`, true);
                    if (state.isPlaying && state.items.length > 1) {
                        state.slideTimer = setTimeout(() => stepMedia(1, { quiet: true }), 1400);
                    }
                }
            };
            nextVid.onended = () => {
                if (!prefs.loopVid && state.isPlaying && myToken === state.playToken) {
                    playMedia(nextIndexFrom(state.currentIdx, 1));
                }
            };
            if (state.isPlaying) nextVid.play().catch(() => {});
            if (isFastFlip) {
                state.settleTimer = setTimeout(() => {
                    if (myToken === state.playToken && nextVid.classList.contains('active')) preloadAround(idx, false);
                }, 160);
            }
            setBgAudioDuck(true);
            curVid.classList.remove('active');
            setTimeout(() => { if (!curVid.classList.contains('active')) curVid.pause(); }, isFastFlip ? 0 : 450);
            state.activeVidBuf = state.activeVidBuf === 1 ? 2 : 1;
        } else {
            setBgAudioDuck(false);
            const nextIt = state.items[(idx + 1) % state.items.length];
            const keepRel = nextIt && nextIt.kind === 'video' ? nextIt.rel : null;
            for (const v of [el.vid1, el.vid2]) {
                v.classList.remove('active');
                v.pause();
                if (v.getAttribute('data-rel') && v.getAttribute('data-rel') !== keepRel) {
                    v.onerror = null;
                    v.onended = null;
                    v.onloadeddata = null;
                    v.removeAttribute('src');
                    v.removeAttribute('data-rel');
                    v.load();
                }
            }
            el.vidControls.style.display = 'none';
            el.filmstrip.classList.remove('has-vid');
            releaseScrubVideo();

            const curImg = state.activeImgBuf === 1 ? el.img1 : el.img2;
            const nextImg = state.activeImgBuf === 1 ? el.img2 : el.img1;
            const pooled = ensureDecoded(item);
            clearKbClasses(nextImg);

            const applySettledFx = () => {
                if (myToken !== state.playToken || !nextImg.classList.contains('active')) return;
                applyMediaFit(nextImg);
                if (prefs.kenburns) {
                    nextImg.classList.add(`kb-${state.kbCounter % 4}`);
                    state.kbCounter++;
                }
                startAmbilight(nextImg);
            };

            if (pooled && pooled.ready && !pooled.failed) {
                nextImg.onload = null; nextImg.onerror = null; nextImg.src = pooled.url;
                applyMediaFit(nextImg);
            } else {
                if (item.ext !== '.avif') {
                    nextImg.onload = null; nextImg.onerror = null; nextImg.src = mediaUrl(item, '/media/thumbnail');
                }
                if (pooled && pooled.promise) {
                    pooled.promise.then(() => {
                        if (myToken !== state.playToken || !nextImg.classList.contains('active')) return;
                        if (!pooled.failed) {
                            nextImg.src = pooled.url;
                            applyMediaFit(nextImg);
                            if (!isFastFlip) startAmbilight(nextImg);
                        } else {
                            showToast(`Не удалось загрузить: ${item.name}`, true);
                            if (state.isPlaying && state.items.length > 1) {
                                clearTimeout(state.slideTimer);
                                state.slideTimer = setTimeout(() => {
                                    if (myToken === state.playToken) stepMedia(1, { quiet: true });
                                }, 1400);
                            }
                        }
                    });
                } else {
                    nextImg.onload = () => { if (myToken === state.playToken) applyMediaFit(nextImg); };
                    nextImg.onerror = () => {
                        if (myToken !== state.playToken) return;
                        showToast(`Не удалось загрузить: ${item.name}`, true);
                        if (state.isPlaying && state.items.length > 1) {
                            clearTimeout(state.slideTimer);
                            state.slideTimer = setTimeout(() => {
                                if (myToken === state.playToken) stepMedia(1, { quiet: true });
                            }, 1400);
                        }
                    };
                    nextImg.src = url;
                }
            }

            nextImg.classList.add('active');
            curImg.classList.remove('active');
            if (isFastFlip) {
                clearKbClasses(curImg);
                state.settleTimer = setTimeout(() => {
                    applySettledFx();
                    if (myToken === state.playToken) preloadAround(idx, false);
                }, 160);
            } else {
                requestAnimationFrame(applySettledFx);
                setTimeout(() => { if (!curImg.classList.contains('active')) clearKbClasses(curImg); }, 460);
            }
            state.activeImgBuf = state.activeImgBuf === 1 ? 2 : 1;

            if (state.isPlaying) {
                resetSlideProgressBar(state.speedMs);
                state.slideTimer = setTimeout(() => {
                    if (myToken === state.playToken) playMedia(nextIndexFrom(state.currentIdx, 1));
                }, state.speedMs);
            }
        }
    }

    // === Вертикальная читалка серий (V) ===
    let readerObs = null;
    let readerPagesData = [];
    const READER_WIDTH_LABELS = { auto: 'Ширина: Авто', compact: 'Ширина: Компакт', full: 'Ширина: Полная' };

    function applyReaderWidth() {
        const w = prefs.readerWidth || 'auto';
        el.readerLayer.classList.toggle('width-compact', w === 'compact');
        el.readerLayer.classList.toggle('width-full', w === 'full');
        if (el.btnReaderWidth) el.btnReaderWidth.textContent = READER_WIDTH_LABELS[w] || READER_WIDTH_LABELS.auto;
    }

    function cycleReaderWidth() {
        const order = ['auto', 'compact', 'full'];
        const next = order[(order.indexOf(prefs.readerWidth || 'auto') + 1) % order.length];
        prefs.readerWidth = next;
        savePrefs();
        applyReaderWidth();
    }

    function stepReaderPage(delta) {
        if (!state.readerMode) return;
        const boxes = Array.from(el.readerLayer.querySelectorAll('.reader-page'));
        if (!boxes.length) return;
        const midY = el.readerLayer.scrollTop + el.readerLayer.clientHeight * 0.25;
        let curIdx = 0;
        for (let i = 0; i < boxes.length; i++) {
            if (boxes[i].offsetTop <= midY + 40) curIdx = i;
        }
        const target = Math.max(0, Math.min(boxes.length - 1, curIdx + delta));
        el.readerLayer.scrollTo({ top: Math.max(0, boxes[target].offsetTop - 72), behavior: 'smooth' });
    }

    function buildReaderPages() {
        if (readerObs) { readerObs.disconnect(); readerObs = null; }
        const cur = state.items[state.currentIdx];
        let pages = state.items;
        let startOffset = state.currentIdx;
        if (cur && cur.gk && !state.activeGroupKey) {
            const gk = cur.gk;
            const grp = [];
            for (let i = 0; i < state.items.length; i++) {
                if (state.items[i].gk === gk) grp.push({ item: state.items[i], origIdx: i });
            }
            if (grp.length >= 2) {
                pages = grp.map((x) => x.item);
                startOffset = Math.max(0, grp.findIndex((x) => x.origIdx === state.currentIdx));
            }
        } else {
            const from = Math.max(0, state.currentIdx - 5);
            const to = Math.min(state.items.length, from + 80);
            pages = state.items.slice(from, to);
            startOffset = state.currentIdx - from;
        }
        readerPagesData = pages;
        el.readerLayer.innerHTML = '';
        const frag = document.createDocumentFragment();
        let targetEl = null;
        pages.forEach((it, i) => {
            const box = document.createElement('div');
            box.className = 'reader-page';
            box.dataset.ridx = String(i);
            if (it.kind === 'video') {
                const v = document.createElement('video');
                v.src = mediaUrl(it, '/media/stream');
                v.controls = true; v.preload = 'metadata'; v.playsInline = true;
                box.appendChild(v);
            } else {
                const im = document.createElement('img');
                im.loading = Math.abs(i - startOffset) <= 3 ? 'eager' : 'lazy';
                im.decoding = 'async';
                im.src = mediaUrl(it, '/media/stream');
                im.alt = it.name;
                box.appendChild(im);
            }
            const num = document.createElement('span');
            num.className = 'reader-num';
            num.textContent = `${i + 1} / ${pages.length}`;
            box.appendChild(num);
            if (i === startOffset) targetEl = box;
            frag.appendChild(box);
        });
        el.readerLayer.appendChild(frag);
        applyReaderWidth();
        if (el.readerPos) el.readerPos.textContent = `${startOffset + 1} / ${pages.length}`;
        if (targetEl) el.readerLayer.scrollTop = Math.max(0, targetEl.offsetTop - 72);

        if (typeof IntersectionObserver === 'function') {
            readerObs = new IntersectionObserver((entries) => {
                let best = null;
                for (const ent of entries) {
                    if (ent.isIntersecting && (!best || ent.intersectionRatio > best.intersectionRatio)) best = ent;
                }
                if (!best) return;
                const ridx = Number(best.target.dataset.ridx || 0);
                if (el.readerPos) el.readerPos.textContent = `${ridx + 1} / ${readerPagesData.length}`;
                const item = readerPagesData[ridx];
                if (item) {
                    const globalIdx = state.items.findIndex((x) => x.rel === item.rel);
                    if (globalIdx >= 0 && globalIdx !== state.currentIdx) {
                        state.currentIdx = globalIdx;
                        updateNowPlaying();
                    }
                    saveResume(item, el.sortSel.value, state.activeGroupKey);
                }
            }, { root: el.readerLayer, threshold: [0.3, 0.6] });
            el.readerLayer.querySelectorAll('.reader-page').forEach((box) => readerObs.observe(box));
        }
    }

    let readerEnteredIdx = -1;
    function enterReaderMode() {
        readerEnteredIdx = state.currentIdx;
        state.readerMode = true;
        state.isPlaying = false;
        clearTimeout(state.slideTimer);
        clearInterval(ambilightTimer);
        resetSlideProgressBar(0);
        el.vid1.pause(); el.vid2.pause();
        el.playerScreen.classList.add('reader-mode');
        el.playerScreen.classList.remove('hide-ui');
        el.readerLayer.style.display = 'flex';
        if (el.readerBar) el.readerBar.style.display = 'flex';
        el.btnReaderToggle.style.borderColor = 'var(--accent)';
        buildReaderPages();
        ensureParticles();
    }

    function exitReaderMode(silent = false) {
        if (!state.readerMode && el.readerLayer.style.display === 'none') return;
        const idxChanged = state.currentIdx !== readerEnteredIdx;
        if (readerObs) { readerObs.disconnect(); readerObs = null; }
        state.readerMode = false;
        el.playerScreen.classList.remove('reader-mode');
        el.readerLayer.style.display = 'none';
        el.readerLayer.innerHTML = '';
        if (el.readerBar) el.readerBar.style.display = 'none';
        el.btnReaderToggle.style.borderColor = '';
        if (!silent && inPlayer()) {
            ensureParticles();
            if (idxChanged) playMedia(state.currentIdx, { skipHistory: true });
            else renderFilmstrip();
        }
    }

    function toggleReaderMode() {
        if (!inPlayer()) return;
        if (state.readerMode) exitReaderMode();
        else enterReaderMode();
    }

    function openReaderFromList() {
        if (!state.items.length) return;
        state.uiForcedHidden = false;
        state.currentIdx = 0;
        el.galleryScreen.classList.remove('active');
        el.playerScreen.classList.add('active');
        updateNowPlaying();
        enterReaderMode();
    }

    // === HUD метаданных (I) ===
    let infoReqToken = 0;
    async function refreshInfoHud() {
        const it = state.items[state.currentIdx];
        if (!it) return;
        const myTok = ++infoReqToken;
        el.infoHud.innerHTML = '';
        const row0 = document.createElement('div'); row0.className = 'info-hud-row';
        const a0 = document.createElement('span'); a0.textContent = 'Файл';
        const b0 = document.createElement('span'); b0.textContent = it.name;
        row0.append(a0, b0);
        const row1 = document.createElement('div'); row1.className = 'info-hud-row';
        const a1 = document.createElement('span'); a1.textContent = 'Загрузка';
        const b1 = document.createElement('span'); b1.textContent = '…';
        row1.append(a1, b1);
        el.infoHud.append(row0, row1);
        try {
            const d = await fetchJson('/api/item_info?scope=' + encodeURIComponent(state.scope) + '&rel=' + encodeURIComponent(it.rel));
            if (myTok !== infoReqToken || !state.infoHudOpen) return;
            const info = d.info;
            const rows = [
                ['Файл', info.name],
                ['Размер', fmtBytes(info.size)],
            ];
            if (info.width && info.height) {
                const mp = info.megapixels ? ` (${info.megapixels} МП)` : '';
                rows.push(['Разрешение', `${info.width}×${info.height}${mp}`]);
            }
            if (info.format) rows.push(['Формат', `${info.format}${info.mode ? ' · ' + info.mode : ''}`]);
            if (info.frames) rows.push(['Кадры', fmtNum(info.frames)]);
            if (info.duration_sec) rows.push(['Длительность', fmtTime(info.duration_sec)]);
            if (info.fps) rows.push(['FPS', String(info.fps)]);
            if (info.folder) rows.push(['Папка', info.folder]);
            if (info.series) rows.push(['Серия', `${info.series.label} (${info.series.pos}/${info.series.total})`]);
            rows.push(['Изменён', new Date(info.mtime * 1000).toLocaleString('ru-RU')]);
            el.infoHud.innerHTML = '';
            for (const [k, v] of rows) {
                const r = document.createElement('div');
                r.className = 'info-hud-row';
                const a = document.createElement('span'); a.textContent = k;
                const b = document.createElement('span'); b.textContent = v;
                r.append(a, b);
                el.infoHud.appendChild(r);
            }
            if (info.path) {
                const act = document.createElement('div');
                act.className = 'info-hud-actions';
                const copyBtn = document.createElement('button');
                copyBtn.className = 'btn-compact';
                copyBtn.style.height = '26px';
                copyBtn.textContent = '📋 Копировать путь';
                copyBtn.onclick = (e) => {
                    e.stopPropagation();
                    navigator.clipboard?.writeText(info.path)
                        .then(() => showToast('Путь скопирован'))
                        .catch(() => showToast(info.path));
                };
                act.appendChild(copyBtn);
                el.infoHud.appendChild(act);
            }
        } catch (err) {
            if (myTok === infoReqToken) el.infoHud.textContent = 'Не удалось прочитать данные: ' + (err.message || err);
        }
    }

    function toggleInfoHud() {
        if (!inPlayer()) return;
        state.infoHudOpen = !state.infoHudOpen;
        el.infoHud.style.display = state.infoHudOpen ? 'flex' : 'none';
        el.btnInfoToggle.style.borderColor = state.infoHudOpen ? 'var(--accent)' : '';
        if (state.infoHudOpen) {
            resetImmersiveTimer();
            el.playerScreen.classList.remove('hide-ui');
            refreshInfoHud();
        }
    }

    // === Привязка событий плеера ===
    let mediaClickTimer = null;
    function bindPlayerEvents() {
        el.mediaLayer.addEventListener('wheel', (e) => {
            if (!inPlayer() || state.readerMode) return;
            e.preventDefault();
            if (prefs.wheelFlip && !e.ctrlKey && pz.zoom === 1) {
                const now = performance.now();
                if (now - state.lastKeyFlipAt < 85) return;
                state.lastKeyFlipAt = now;
                stepMedia(e.deltaY > 0 ? 1 : -1);
                return;
            }
            const factor = e.deltaY < 0 ? 1.18 : 0.85;
            zoomAtPoint(pz.zoom * factor, e.clientX, e.clientY);
        }, { passive: false });

        el.mediaLayer.addEventListener('mousedown', (e) => {
            dragMoved = false;
            if (pz.zoom <= 1) return;
            pz.dragging = true; pz.sx = e.clientX - pz.cx; pz.sy = e.clientY - pz.cy;
        });
        window.addEventListener('mousemove', (e) => {
            if (!pz.dragging) return;
            dragMoved = true; pz.cx = e.clientX - pz.sx; pz.cy = e.clientY - pz.sy;
            applyPanZoom();
        });
        window.addEventListener('mouseup', () => { pz.dragging = false; });

        el.mediaLayer.addEventListener('dblclick', (e) => {
            e.stopPropagation();
            clearTimeout(mediaClickTimer);
            mediaClickTimer = null;
            if (pz.zoom > 1.05) resetPanZoom();
            else zoomAtPoint(2.2, e.clientX, e.clientY);
        });

        let touchStartX = null, touchStartY = null;
        el.mediaLayer.addEventListener('touchstart', (e) => {
            if (e.touches.length === 1) { touchStartX = e.touches[0].clientX; touchStartY = e.touches[0].clientY; }
        }, { passive: true });
        el.mediaLayer.addEventListener('touchend', (e) => {
            if (touchStartX === null || pz.zoom > 1 || state.readerMode) return;
            const dx = e.changedTouches[0].clientX - touchStartX;
            const dy = e.changedTouches[0].clientY - touchStartY;
            touchStartX = null; touchStartY = null;
            if (Math.abs(dx) > 55 && Math.abs(dx) > Math.abs(dy) * 1.4) stepMedia(dx < 0 ? 1 : -1);
        }, { passive: true });

        el.playerScreen.addEventListener('mousemove', resetImmersiveTimer);
        el.playerScreen.addEventListener('click', resetImmersiveTimer);

        el.mediaLayer.onclick = (e) => {
            if (dragMoved || pz.zoom > 1 || state.readerMode) return;
            clearTimeout(mediaClickTimer);
            if (e.detail >= 2) { mediaClickTimer = null; return; }
            const x = e.clientX;
            const w = window.innerWidth;
            // Short disambiguation delay so double-clicking left/right edges zooms in place instead of flipping slides.
            mediaClickTimer = setTimeout(() => {
                mediaClickTimer = null;
                if (!inPlayer() || state.readerMode || pz.zoom > 1) return;
                if (x < w * 0.24) stepMedia(-1);
                else if (x > w * 0.76) stepMedia(1);
                else el.btnTogglePlay.click();
            }, 175);
        };

        el.btnResetCam.onclick = (e) => { e.stopPropagation(); resetPanZoom(); };
        el.btnReaderToggle.onclick = (e) => { e.stopPropagation(); toggleReaderMode(); };
        el.btnInfoToggle.onclick = (e) => { e.stopPropagation(); toggleInfoHud(); };

        el.vid1.ontimeupdate = () => { if (el.vid1.classList.contains('active')) syncVidBar(el.vid1); };
        el.vid2.ontimeupdate = () => { if (el.vid2.classList.contains('active')) syncVidBar(el.vid2); };
        function syncVidBar(v) {
            if (!Number.isFinite(v.duration) || v.duration <= 0) return;
            el.vidFill.style.width = ((v.currentTime / v.duration) * 100) + '%';
            el.vidTimeCurr.textContent = fmtTime(v.currentTime);
            el.vidTimeTotal.textContent = fmtTime(v.duration);
        }

        el.vidProgress.onclick = (e) => {
            e.stopPropagation();
            const v = currentVideoEl();
            if (!v || !Number.isFinite(v.duration) || v.duration <= 0) return;
            const r = el.vidProgress.getBoundingClientRect();
            v.currentTime = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * v.duration;
        };

        let lastScrubTs = 0;
        el.vidProgress.addEventListener('mousemove', (e) => {
            const v = currentVideoEl();
            if (!v || !Number.isFinite(v.duration) || v.duration <= 0) return;
            const r = el.vidProgress.getBoundingClientRect();
            const pct = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
            const t = pct * v.duration;
            el.scrubPreview.style.display = 'block';
            el.scrubPreview.style.left = (pct * 100) + '%';
            el.scrubTime.textContent = fmtTime(t);
            const now = performance.now();
            if (now - lastScrubTs < 120) return;
            lastScrubTs = now;
            if (el.scrubVideo.getAttribute('data-src') !== v.currentSrc) {
                el.scrubVideo.setAttribute('data-src', v.currentSrc);
                el.scrubVideo.src = v.currentSrc;
            }
            try { el.scrubVideo.currentTime = t; } catch {}
        });
        el.vidProgress.addEventListener('mouseleave', () => { el.scrubPreview.style.display = 'none'; });

        let resizeTimer = null;
        window.addEventListener('resize', () => {
            clearTimeout(resizeTimer);
            resizeTimer = setTimeout(() => { resizeCanvases(); if (inPlayer()) applyFitToActive(); }, 120);
        });
        resizeCanvases();
    }

    window.NexusPlayer = {
        bindPlayerEvents,
        initAudioVisualizer,
        ensureVizLoop,
        ensureParticles,
        startAmbilight,
        clearAmbilightTimer: () => clearInterval(ambilightTimer),
        clearKbClasses,
        currentVideoEl,
        updateFavButtonUI,
        updatePlayUI,
        updateNowPlaying,
        renderFilmstrip,
        preloadAround,
        resetImmersiveTimer,
        resetSlideProgressBar,
        setBgAudioDuck,
        applyTransitionClass,
        applyFitToActive,
        cycleFitMode,
        toggleQuickZoom,
        stepHistoryBack,
        cycleReaderWidth,
        stepReaderPage,
        buildReaderPages,
        startPlay,
        closePlayer,
        playMedia,
        stepMedia,
        nextIndexFrom,
        jumpGroup,
        jumpRandom,
        reshuffleMix,
        toggleReaderMode,
        openReaderFromList,
        toggleInfoHud,
    };
})();
