(() => {
    'use strict';

    const C = window.NexusCore;
    const G = window.NexusGallery;
    const P = window.NexusPlayer;
    const { state, el, prefs, savePrefs, fmtNum, showToast, fetchJson, inPlayer, MIX_MODES } = C;

    function applyPrefsToUI() {
        document.documentElement.style.setProperty('--tile-size', prefs.tileSize + 'px');
        el.tileSizeInp.value = String(prefs.tileSize);
        el.sortSel.value = prefs.sort;
        el.playerSortSel.value = prefs.sort;
        el.groupSel.value = prefs.group;
        el.speedInp.value = String(prefs.speedSec);
        el.speedVal.textContent = `${prefs.speedSec}s`;
        state.speedMs = prefs.speedSec * 1000;
        el.bgVolInp.value = String(prefs.bgVol);
        el.bgVolVal.textContent = `${prefs.bgVol}%`;
        el.bgAudio.volume = prefs.bgVol / 100;
        el.vidVolInp.value = String(prefs.vidVol);
        el.vid1.volume = prefs.vidVol / 100;
        el.vid2.volume = prefs.vidVol / 100;
        el.btnVidMute.textContent = `🔊 ${prefs.vidVol}%`;
        el.fxAmbilight.checked = !!prefs.ambilight;
        el.fxParticles.checked = !!prefs.particles;
        el.fxKenburns.checked = !!prefs.kenburns;
        el.fxViz.checked = !!prefs.viz;
        el.fxShuffleNext.checked = !!prefs.shuffleNext;
        el.fxLoopVid.checked = !!prefs.loopVid;
        if (el.fxFitMode) el.fxFitMode.value = prefs.fitMode || 'contain';
        el.fxAudioDuck.checked = prefs.audioDuck !== false;
        if (el.fxTransition) el.fxTransition.value = prefs.transition || 'fade';
        el.fxWheelFlip.checked = !!prefs.wheelFlip;
        el.chkHideDups.checked = !!prefs.hideDups;
        if (el.btnVidSpeed) el.btnVidSpeed.textContent = `${prefs.vidSpeed || 1}×`;
        el.vid1.playbackRate = Number(prefs.vidSpeed || 1);
        el.vid2.playbackRate = Number(prefs.vidSpeed || 1);
        el.ambilight.classList.toggle('off', !prefs.ambilight);
        el.vizCanvas.classList.toggle('off', !prefs.viz);
        P.applyFitToActive();
        P.applyTransitionClass();
        G.syncReshuffleButtons();
    }

    function updateAudioLabel() {
        if (!el.fxAudioLabel) return;
        const cur = state.bgPlaylist[state.bgIdx];
        if (!cur) {
            el.fxAudioLabel.textContent = 'Аудио: пусто';
            el.fxAudioLabel.title = 'Положи треки (.mp3/.wav/.ogg/.flac/.m4a/.opus) в папку audio/';
            return;
        }
        const label = typeof cur === 'string' ? cur.split(/[\\/]/).pop() : cur.name;
        el.fxAudioLabel.textContent = `♫ ${label}`;
        el.fxAudioLabel.title = `${label} (${state.bgIdx + 1}/${state.bgPlaylist.length})`;
    }

    function playBgTrack(idx, autoStart = false) {
        if (!state.bgPlaylist.length) {
            updateAudioLabel();
            return;
        }
        state.bgIdx = ((idx % state.bgPlaylist.length) + state.bgPlaylist.length) % state.bgPlaylist.length;
        const tr = state.bgPlaylist[state.bgIdx];
        const url = typeof tr === 'string'
            ? '/media/stream?path=' + encodeURIComponent(tr)
            : '/media/stream?scope=audio&rel=' + encodeURIComponent(tr.rel);
        el.bgAudio.src = url;
        updateAudioLabel();
        if (autoStart && prefs.bgVol > 0) {
            P.initAudioVisualizer();
            el.bgAudio.play().then(P.ensureVizLoop).catch(() => {});
        }
    }

    async function loadAudioPlaylist(notify = false) {
        try {
            const d = await fetchJson('/api/audio_playlist');
            state.bgPlaylist = d.playlist || [];
            state.bgIdx = 0;
            if (state.bgPlaylist.length > 0) {
                playBgTrack(0, false);
            } else {
                updateAudioLabel();
            }
            if (notify) showToast(`Папка audio/: ${state.bgPlaylist.length} трек(ов)`);
        } catch {}
    }

    // === Командная палитра (Ctrl+K) ===
    let paletteItems = [];
    let paletteIdx = 0;
    let paletteSearchTimer = null;

    function buildBasePaletteActions() {
        const actions = [
            { label: '🎲 Слайдшоу: Случайные серии', hint: 'микс', run: () => setMix('series_mix') },
            { label: '📚 Слайдшоу: Только серии (2+)', hint: 'микс', run: () => setMix('series_only') },
            { label: '✨ Слайдшоу: Полурандом (умный)', hint: 'микс', run: () => setMix('smart_semi') },
            { label: '🕒 Слайдшоу: Сессии по времени', hint: 'микс', run: () => setMix('time_burst') },
            { label: '📁 Слайдшоу: Микс по папкам', hint: 'микс', run: () => setMix('folder_mix') },
            { label: '🔀 Перемешать заново', hint: 'S', run: () => P.reshuffleMix() },
            { label: '📚 Открыть каталог серий', hint: 'L', run: () => G.openSeriesModal() },
            { label: '🎲 Случайный файл', hint: 'R', run: () => P.jumpRandom() },
            { label: '📜 Вертикальная читалка', hint: 'V', run: () => (inPlayer() ? P.toggleReaderMode() : P.openReaderFromList()) },
            { label: '📂 Папка, кэш и дубликаты', hint: 'окно', run: () => openFolderModal() },
            { label: '🔎 Найти точные дубликаты', hint: 'blake2b', run: () => triggerDupScan(true) },
            { label: '❓ Горячие клавиши', hint: '?', run: () => el.helpModal.classList.add('open') },
            { label: '⏮ Предыдущий аудиотрек', hint: 'audio', run: () => el.btnAudioPrev && el.btnAudioPrev.click() },
            { label: '⏭ Следующий аудиотрек', hint: 'N', run: () => el.btnAudioNext.click() },
            { label: '⛶ Вписывание (целиком / умный / экран)', hint: 'C', run: () => P.cycleFitMode() },
        ];
        if (state.config && Array.isArray(state.config.folders)) {
            for (const f of state.config.folders) {
                if (f.kind === 'dir' && f.count > 0) {
                    actions.push({
                        label: `📁 ${f.label}`,
                        hint: `${fmtNum(f.count)} шт.`,
                        run: () => {
                            state.activeGroupKey = '';
                            state.activeGroupLabel = '';
                            el.folderSel.value = f.value;
                            G.loadPlaylist();
                        },
                    });
                }
            }
        }
        return actions;
    }

    function setMix(mode) {
        prefs.sort = mode; savePrefs();
        el.sortSel.value = mode;
        el.playerSortSel.value = mode;
        state.mixSeed = Math.floor(Math.random() * 1_000_000_000);
        G.loadPlaylist({ startAtZero: true });
    }

    function renderPaletteList(list) {
        paletteItems = list;
        paletteIdx = 0;
        el.paletteResults.innerHTML = '';
        if (!list.length) {
            el.paletteResults.innerHTML = '<div style="padding:18px; text-align:center; color:var(--text-muted); font-size:13px;">Ничего не найдено</div>';
            return;
        }
        list.forEach((it, i) => {
            const btn = document.createElement('button');
            btn.className = 'palette-item' + (i === 0 ? ' selected' : '');
            const lbl = document.createElement('span'); lbl.className = 'pal-label'; lbl.textContent = it.label;
            const hnt = document.createElement('span'); hnt.className = 'pal-hint'; hnt.textContent = it.hint || '';
            btn.append(lbl, hnt);
            btn.onclick = () => { closePalette(); it.run(); };
            el.paletteResults.appendChild(btn);
        });
    }

    function openPalette() {
        el.paletteModal.classList.add('open');
        el.paletteInp.value = '';
        renderPaletteList(buildBasePaletteActions());
        el.paletteInp.focus();
    }

    function closePalette() {
        el.paletteModal.classList.remove('open');
    }

    function updatePaletteResults() {
        const q = el.paletteInp.value.trim().toLowerCase();
        const base = buildBasePaletteActions();
        const filtered = q ? base.filter((a) => a.label.toLowerCase().includes(q) || (a.hint || '').toLowerCase().includes(q)) : base;
        renderPaletteList(filtered.slice(0, 30));
        if (q.length >= 2) {
            clearTimeout(paletteSearchTimer);
            paletteSearchTimer = setTimeout(async () => {
                try {
                    const d = await fetchJson('/api/series_catalog?limit=10&q=' + encodeURIComponent(q));
                    if (el.paletteInp.value.trim().toLowerCase() !== q) return;
                    const extras = (d.items || []).map((s) => ({
                        label: `📚 ${s.label}`,
                        hint: `${fmtNum(s.count)} стр.`,
                        run: () => G.openSeries(s.key, s.label, false),
                    }));
                    renderPaletteList([...filtered.slice(0, 12), ...extras]);
                } catch {}
            }, 140);
        }
    }

    function openFolderModal() {
        el.folderModal.classList.add('open');
        el.newPathInp.focus();
        el.newPathInp.select();
        fetchJson('/api/status').then((s) => {
            G.updateCacheInfoUI(s.thumbs_cached, s.stats && s.stats.total, s.prewarm, null);
            G.updateDupInfoUI(s.dups);
        }).catch(() => {});
    }

    async function triggerDupScan(openWhenReady = false) {
        try {
            const d = await fetchJson('/api/duplicates/scan', { method: 'POST' });
            G.updateDupInfoUI(d.dups);
            if (openWhenReady && d.dups && d.dups.ready) {
                G.openDuplicatesModal();
            } else {
                showToast('Запущена проверка точных дубликатов...');
            }
        } catch (err) {
            showToast('Ошибка проверки: ' + (err.message || err), true);
        }
    }

    function bindAllEvents() {
        P.bindPlayerEvents();

        el.bgAudio.onended = () => {
            if (!state.bgPlaylist.length) return;
            playBgTrack(state.bgIdx + 1, true);
        };

        el.btnTogglePlay.onclick = (e) => {
            if (e) e.stopPropagation();
            P.initAudioVisualizer();
            state.isPlaying = !state.isPlaying;
            P.updatePlayUI();
            const v = P.currentVideoEl();
            if (state.isPlaying) {
                if (v) v.play().catch(() => {});
                P.setBgAudioDuck(!!v);
                if (!v) {
                    clearTimeout(state.slideTimer);
                    P.resetSlideProgressBar(state.speedMs);
                    const tok = state.playToken;
                    state.slideTimer = setTimeout(() => {
                        if (tok === state.playToken) P.playMedia(P.nextIndexFrom(state.currentIdx, 1));
                    }, state.speedMs);
                }
                if (state.bgPlaylist.length > 0 && prefs.bgVol > 0) el.bgAudio.play().then(P.ensureVizLoop).catch(() => {});
            } else {
                clearTimeout(state.slideTimer);
                P.resetSlideProgressBar(0);
                if (v) v.pause();
                P.setBgAudioDuck(false);
            }
        };

        C.$('btn-prev').onclick = (e) => { e.stopPropagation(); P.stepMedia(-1); };
        C.$('btn-next').onclick = (e) => { e.stopPropagation(); P.stepMedia(1); };
        C.$('btn-back').onclick = (e) => { e.stopPropagation(); P.closePlayer(); };
        C.$('btn-player-random').onclick = (e) => { e.stopPropagation(); P.jumpRandom(); };
        C.$('btn-random-jump').onclick = () => P.jumpRandom();
        C.$('btn-start').onclick = () => P.startPlay(0, true);
        C.$('btn-load-more').onclick = () => G.appendNextPage();
        C.$('btn-reveal').onclick = (e) => { e.stopPropagation(); G.revealItem(state.items[state.currentIdx]); };
        C.$('btn-open-palette').onclick = openPalette;
        C.$('btn-open-help').onclick = () => el.helpModal.classList.add('open');
        C.$('btn-player-help').onclick = (e) => { e.stopPropagation(); el.helpModal.classList.add('open'); };
        C.$('btn-close-help').onclick = () => el.helpModal.classList.remove('open');
        el.helpModal.addEventListener('click', (e) => { if (e.target === el.helpModal) el.helpModal.classList.remove('open'); });
        C.$('btn-open-series').onclick = () => G.openSeriesModal();
        C.$('btn-open-folder-modal').onclick = openFolderModal;
        el.btnScrollTop.onclick = () => el.galleryScreen.scrollTo({ top: 0, behavior: 'smooth' });
        el.galleryScreen.addEventListener('scroll', () => {
            el.btnScrollTop.classList.toggle('show', el.galleryScreen.scrollTop > 480);
        }, { passive: true });
        if (el.btnReaderWidth) el.btnReaderWidth.onclick = (e) => { e.stopPropagation(); P.cycleReaderWidth(); };
        if (el.btnReaderPrev) el.btnReaderPrev.onclick = (e) => { e.stopPropagation(); P.jumpGroup(-1); };
        if (el.btnReaderNext) el.btnReaderNext.onclick = (e) => { e.stopPropagation(); P.jumpGroup(1); };
        el.btnFav.onclick = (e) => { e.stopPropagation(); G.toggleFavoriteItem(state.currentIdx); };
        el.dirLabel.onclick = () => G.openDirInExplorer('');
        el.btnReshuffle.onclick = () => P.reshuffleMix();
        el.btnPlayerReshuffle.onclick = (e) => { e.stopPropagation(); P.reshuffleMix(); };

        C.$('btn-fullscreen').onclick = (e) => {
            e.stopPropagation();
            if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
            else document.documentElement.requestFullscreen().catch(() => {});
        };

        el.fxBtn.onclick = (e) => { e.stopPropagation(); el.fxPopover.classList.toggle('open'); };
        document.addEventListener('click', (e) => {
            if (!el.fxPopover.contains(e.target) && e.target !== el.fxBtn) el.fxPopover.classList.remove('open');
        });
        el.fxAmbilight.onchange = () => {
            prefs.ambilight = el.fxAmbilight.checked; savePrefs();
            el.ambilight.classList.toggle('off', !prefs.ambilight);
            if (!prefs.ambilight) P.clearAmbilightTimer();
            else {
                const active = P.currentVideoEl() || (el.img1.classList.contains('active') ? el.img1 : el.img2);
                if (active) P.startAmbilight(active);
            }
        };
        el.fxParticles.onchange = () => { prefs.particles = el.fxParticles.checked; savePrefs(); P.ensureParticles(); };
        el.fxKenburns.onchange = () => {
            prefs.kenburns = el.fxKenburns.checked; savePrefs();
            if (!prefs.kenburns) { P.clearKbClasses(el.img1); P.clearKbClasses(el.img2); }
        };
        el.fxViz.onchange = () => {
            prefs.viz = el.fxViz.checked; savePrefs();
            el.vizCanvas.classList.toggle('off', !prefs.viz);
            P.ensureVizLoop();
        };
        el.fxShuffleNext.onchange = () => {
            prefs.shuffleNext = el.fxShuffleNext.checked; savePrefs();
            state.shuffleQueue = [];
            if (inPlayer()) P.preloadAround(state.currentIdx);
        };
        el.fxLoopVid.onchange = () => {
            prefs.loopVid = el.fxLoopVid.checked; savePrefs();
            el.vid1.loop = prefs.loopVid; el.vid2.loop = prefs.loopVid;
        };
        if (el.fxFitMode) {
            el.fxFitMode.onchange = () => {
                prefs.fitMode = el.fxFitMode.value; savePrefs();
                P.applyFitToActive();
                const labels = { contain: 'целиком', smart: 'умный auto-fit', cover: 'весь экран' };
                showToast(`Вписывание: ${labels[prefs.fitMode] || prefs.fitMode}`);
            };
        }
        el.fxAudioDuck.onchange = () => {
            prefs.audioDuck = el.fxAudioDuck.checked; savePrefs();
            P.setBgAudioDuck(!!P.currentVideoEl());
        };
        if (el.fxTransition) {
            el.fxTransition.onchange = () => {
                prefs.transition = el.fxTransition.value; savePrefs();
                P.applyTransitionClass();
            };
        }
        if (el.btnAudioPrev) {
            el.btnAudioPrev.onclick = (e) => {
                e.stopPropagation();
                if (!state.bgPlaylist.length) { showToast('В папке audio/ нет треков'); return; }
                playBgTrack(state.bgIdx - 1, inPlayer());
                showToast(`♫ ${typeof state.bgPlaylist[state.bgIdx] === 'string' ? '' : state.bgPlaylist[state.bgIdx].name}`);
            };
        }
        el.btnAudioNext.onclick = (e) => {
            e.stopPropagation();
            if (!state.bgPlaylist.length) { showToast('В папке audio/ нет треков'); return; }
            playBgTrack(state.bgIdx + 1, inPlayer());
            showToast(`♫ ${typeof state.bgPlaylist[state.bgIdx] === 'string' ? '' : state.bgPlaylist[state.bgIdx].name}`);
        };
        el.btnAudioReload.onclick = (e) => { e.stopPropagation(); loadAudioPlaylist(true); };
        if (el.btnVidSpeed) {
            const speeds = [0.5, 1, 1.25, 1.5, 2];
            el.btnVidSpeed.onclick = (e) => {
                e.stopPropagation();
                const idx = speeds.indexOf(Number(prefs.vidSpeed || 1));
                const next = speeds[(idx + 1) % speeds.length];
                prefs.vidSpeed = next; savePrefs();
                el.vid1.playbackRate = next; el.vid2.playbackRate = next;
                el.btnVidSpeed.textContent = `${next}×`;
            };
        }
        el.fxWheelFlip.onchange = () => {
            prefs.wheelFlip = el.fxWheelFlip.checked; savePrefs();
            showToast(prefs.wheelFlip ? 'Колесо листает слайды (зум: Ctrl+колесо)' : 'Колесо меняет масштаб');
        };

        el.activeGroupPill.onclick = () => {
            state.activeGroupKey = '';
            state.activeGroupLabel = '';
            G.loadPlaylist();
        };
        el.nowSeries.onclick = (e) => {
            e.stopPropagation();
            const it = state.items[state.currentIdx];
            if (!it || !it.gk) return;
            if (state.activeGroupKey === it.gk) {
                state.activeGroupKey = '';
                state.activeGroupLabel = '';
                showToast('Показаны все файлы');
            } else {
                state.activeGroupKey = it.gk;
                state.activeGroupLabel = it.gl || it.gk;
                showToast(`Фильтр серии: ${state.activeGroupLabel}`);
            }
            G.loadPlaylist({ keepPath: it.rel });
        };

        el.folderSel.onchange = () => { state.activeGroupKey = ''; state.activeGroupLabel = ''; G.loadPlaylist(); };
        el.sortSel.onchange = () => {
            prefs.sort = el.sortSel.value; savePrefs();
            el.playerSortSel.value = prefs.sort;
            if (MIX_MODES.has(prefs.sort)) state.mixSeed = Math.floor(Math.random() * 1_000_000_000);
            G.loadPlaylist();
        };
        el.playerSortSel.onchange = () => {
            prefs.sort = el.playerSortSel.value; savePrefs();
            el.sortSel.value = prefs.sort;
            if (MIX_MODES.has(prefs.sort)) {
                state.mixSeed = Math.floor(Math.random() * 1_000_000_000);
                G.loadPlaylist({ startAtZero: true });
            } else {
                const cur = state.items[state.currentIdx];
                G.loadPlaylist({ keepPath: cur ? cur.rel : null });
            }
        };
        el.groupSel.onchange = async () => {
            prefs.group = el.groupSel.value; savePrefs();
            if (prefs.group !== 'none' && state.items.length < state.totalItemsHint && state.fullLoadPromise) {
                try { await state.fullLoadPromise; } catch {}
            }
            G.resetAndRenderGallery();
        };
        el.tileSizeInp.oninput = (e) => {
            prefs.tileSize = Number(e.target.value); savePrefs();
            document.documentElement.style.setProperty('--tile-size', prefs.tileSize + 'px');
        };
        el.kindFilter.addEventListener('click', (e) => {
            const btn = e.target.closest('button[data-kind]');
            if (!btn) return;
            state.kindFilter = btn.dataset.kind;
            el.kindFilter.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === btn));
            G.loadPlaylist();
        });
        el.searchInp.addEventListener('input', () => {
            el.searchClear.classList.toggle('visible', el.searchInp.value.length > 0);
            clearTimeout(state.searchTimer);
            state.searchTimer = setTimeout(() => { state.searchQuery = el.searchInp.value.trim(); G.loadPlaylist(); }, 150);
        });
        el.searchClear.onclick = () => {
            el.searchInp.value = ''; state.searchQuery = '';
            el.searchClear.classList.remove('visible');
            G.loadPlaylist(); el.searchInp.focus();
        };

        C.$('btn-rescan').onclick = async () => {
            showToast('Пересканирую все подпапки...');
            try {
                const d = await fetchJson('/api/rescan', { method: 'POST' });
                await G.loadConfig(true);
                await G.loadPlaylist();
                showToast(`Индекс обновлён: ${fmtNum(d.stats.total)} файлов (${d.stats.scan_ms} мс)`);
            } catch (err) {
                showToast('Ошибка сканирования: ' + (err.message || err), true);
            }
        };

        el.speedInp.oninput = (e) => {
            prefs.speedSec = Number(e.target.value); savePrefs();
            state.speedMs = prefs.speedSec * 1000;
            el.speedVal.textContent = `${prefs.speedSec}s`;
        };
        el.bgVolInp.oninput = (e) => {
            prefs.bgVol = Number(e.target.value); savePrefs();
            el.bgVolVal.textContent = `${prefs.bgVol}%`;
            P.setBgAudioDuck(!!P.currentVideoEl() && state.isPlaying);
        };
        el.vidVolInp.oninput = (e) => {
            prefs.vidVol = Number(e.target.value); savePrefs();
            const v = prefs.vidVol / 100;
            el.vid1.volume = v; el.vid2.volume = v;
            el.vid1.muted = false; el.vid2.muted = false;
            el.btnVidMute.textContent = `🔊 ${prefs.vidVol}%`;
            el.btnVidMute.style.color = '#fff';
        };
        el.btnVidMute.onclick = (e) => {
            e.stopPropagation();
            const m = !el.vid1.muted;
            el.vid1.muted = m; el.vid2.muted = m;
            el.btnVidMute.textContent = m ? '🔇 Выкл' : `🔊 ${prefs.vidVol}%`;
            el.btnVidMute.style.color = m ? 'var(--accent)' : '#fff';
            P.setBgAudioDuck(!!P.currentVideoEl() && !m);
        };

        // Модалка папки / кэша / дубликатов
        const closeFolderModal = () => el.folderModal.classList.remove('open');
        C.$('btn-close-modal').onclick = closeFolderModal;
        C.$('btn-cancel-modal').onclick = closeFolderModal;
        el.folderModal.addEventListener('click', (e) => { if (e.target === el.folderModal) closeFolderModal(); });
        C.$('btn-open-current-dir').onclick = () => G.openDirInExplorer('');

        el.btnPrewarmToggle.onclick = async () => {
            const running = !!(state.config && state.config.prewarm && state.config.prewarm.running) || !!state.prewarmPollTimer;
            try {
                if (running) {
                    await fetchJson('/api/thumbs/stop', { method: 'POST' });
                    showToast('Остановка прогрева...');
                } else {
                    const d = await fetchJson('/api/thumbs/prewarm', {
                        method: 'POST', headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ folder: el.folderSel.value || '__all__' }),
                    });
                    if (state.config) state.config.prewarm = d.prewarm;
                    el.btnPrewarmToggle.textContent = '⏹ Стоп';
                    G.startPrewarmPolling();
                    showToast('Фоновый прогрев WebP-миниатюр запущен');
                }
            } catch (err) { showToast('Ошибка прогрева: ' + (err.message || err), true); }
        };

        el.btnCleanStale.onclick = async () => {
            try {
                const d = await fetchJson('/api/cache/cleanup', { method: 'POST' });
                showToast(`Удалено ${fmtNum(d.removed)} старых JPG (${C.fmtBytes(d.freed_bytes)})`);
                G.loadConfig(true).catch(() => {});
            } catch (err) { showToast('Ошибка очистки: ' + (err.message || err), true); }
        };

        el.btnDupScan.onclick = () => triggerDupScan(false);
        el.btnDupOpen.onclick = () => G.openDuplicatesModal();
        el.chkHideDups.onchange = () => {
            prefs.hideDups = el.chkHideDups.checked; savePrefs();
            G.loadPlaylist();
        };

        C.$('btn-pick-folder').onclick = async () => {
            const btn = C.$('btn-pick-folder'); btn.disabled = true;
            try {
                const d = await fetchJson('/api/pick_folder', { method: 'POST' });
                if (d.success && d.path) el.newPathInp.value = d.path;
            } catch (err) {
                if (!String(err.message).includes('cancelled')) showToast(String(err.message || err), true);
            } finally { btn.disabled = false; }
        };

        el.chkSubfolders.onchange = async () => {
            try {
                await fetchJson('/api/settings', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ include_subfolders: el.chkSubfolders.checked }),
                });
                await G.loadPlaylist();
            } catch (err) { showToast('Ошибка сохранения: ' + (err.message || err), true); }
        };

        C.$('btn-apply-root').onclick = async () => {
            const newPath = el.newPathInp.value.trim();
            if (!newPath) return;
            try {
                const d = await fetchJson('/api/change_root', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ path: newPath }),
                });
                closeFolderModal();
                showToast(d.msg);
                state.activeGroupKey = ''; state.activeGroupLabel = '';
                await G.loadConfig(false);
                await G.loadPlaylist();
            } catch (err) { showToast(String(err.message || err), true); }
        };

        // Модалка серий
        C.$('btn-close-series').onclick = () => el.seriesModal.classList.remove('open');
        el.seriesModal.addEventListener('click', (e) => { if (e.target === el.seriesModal) el.seriesModal.classList.remove('open'); });
        el.seriesKindFilter.addEventListener('click', (e) => {
            const btn = e.target.closest('button[data-skind]');
            if (!btn) return;
            G.seriesState.kind = btn.dataset.skind;
            el.seriesKindFilter.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b === btn));
            G.loadSeriesCatalog(true);
        });
        el.seriesSortSel.onchange = () => G.loadSeriesCatalog(true);
        el.seriesSearchInp.addEventListener('input', () => {
            clearTimeout(G.seriesState.timer);
            G.seriesState.timer = setTimeout(() => G.loadSeriesCatalog(true), 150);
        });
        el.btnSeriesMore.onclick = () => G.loadSeriesCatalog(false);

        // Модалка дубликатов
        C.$('btn-close-dups').onclick = () => el.dupsModal.classList.remove('open');
        el.dupsModal.addEventListener('click', (e) => { if (e.target === el.dupsModal) el.dupsModal.classList.remove('open'); });
        if (el.dupsFilter) {
            el.dupsFilter.addEventListener('click', (e) => {
                const btn = e.target.closest('button[data-dfilter]');
                if (!btn) return;
                G.dupState.filter = btn.dataset.dfilter;
                G.loadDuplicatesPage(true);
            });
        }

        // Автопауза таймера слайдшоу при сворачивании вкладки
        let pausedByVisibility = false;
        document.addEventListener('visibilitychange', () => {
            if (!inPlayer() || state.readerMode) return;
            if (document.hidden && state.isPlaying) {
                pausedByVisibility = true;
                clearTimeout(state.slideTimer);
                P.resetSlideProgressBar(0);
            } else if (!document.hidden && pausedByVisibility) {
                pausedByVisibility = false;
                if (state.isPlaying && !P.currentVideoEl()) {
                    P.resetSlideProgressBar(state.speedMs);
                    const tok = state.playToken;
                    state.slideTimer = setTimeout(() => {
                        if (tok === state.playToken && state.isPlaying) P.playMedia(P.nextIndexFrom(state.currentIdx, 1));
                    }, state.speedMs);
                }
            }
        });

        // Палитра (Ctrl+K)
        el.paletteModal.addEventListener('click', (e) => { if (e.target === el.paletteModal) closePalette(); });
        el.paletteInp.addEventListener('input', updatePaletteResults);
        el.paletteInp.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') { e.preventDefault(); closePalette(); return; }
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                paletteIdx = Math.min(paletteItems.length - 1, paletteIdx + 1);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                paletteIdx = Math.max(0, paletteIdx - 1);
            } else if (e.key === 'Enter' && paletteItems[paletteIdx]) {
                e.preventDefault();
                const chosen = paletteItems[paletteIdx];
                closePalette(); chosen.run();
                return;
            } else return;
            el.paletteResults.querySelectorAll('.palette-item').forEach((b, i) => {
                b.classList.toggle('selected', i === paletteIdx);
                if (i === paletteIdx) b.scrollIntoView({ block: 'nearest' });
            });
        });

        // Глобальная клавиатура
        document.addEventListener('keydown', (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
                e.preventDefault();
                if (el.paletteModal.classList.contains('open')) closePalette();
                else openPalette();
                return;
            }
            if (el.paletteModal.classList.contains('open')) return;
            if (el.helpModal.classList.contains('open')) {
                if (e.key === 'Escape' || e.key === '?') el.helpModal.classList.remove('open');
                return;
            }
            if (el.seriesModal.classList.contains('open')) {
                if (e.key === 'Escape') el.seriesModal.classList.remove('open');
                return;
            }
            if (el.dupsModal.classList.contains('open')) {
                if (e.key === 'Escape') el.dupsModal.classList.remove('open');
                return;
            }
            if (el.folderModal.classList.contains('open')) {
                if (e.key === 'Escape') closeFolderModal();
                if (e.key === 'Enter' && document.activeElement === el.newPathInp) C.$('btn-apply-root').click();
                return;
            }

            const tag = (document.activeElement && document.activeElement.tagName) || '';
            const isTyping = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';

            if (!inPlayer()) {
                if (e.key === '/' && !isTyping) { e.preventDefault(); el.searchInp.focus(); }
                else if (e.key === '?' && !isTyping) { e.preventDefault(); el.helpModal.classList.add('open'); }
                else if (e.key.toLowerCase() === 'l' && !isTyping) { e.preventDefault(); G.openSeriesModal(); }
                else if (e.key === 'Escape' && document.activeElement === el.searchInp) el.searchInp.blur();
                return;
            }

            if (isTyping) return;
            const k = e.key.toLowerCase();

            if (state.readerMode && (k === 'j' || e.key === 'ArrowDown')) {
                e.preventDefault(); P.stepReaderPage(1); return;
            }
            if (state.readerMode && (k === 'k' || e.key === 'ArrowUp')) {
                e.preventDefault(); P.stepReaderPage(-1); return;
            }
            if (state.readerMode && k === 'w') {
                e.preventDefault(); P.cycleReaderWidth(); return;
            }

            if (!state.readerMode && (e.key === 'ArrowRight' || k === 'd' || e.key === 'ArrowLeft' || k === 'a')) {
                if (e.repeat) {
                    const now = performance.now();
                    if (now - state.lastKeyFlipAt < 95) return;
                    state.lastKeyFlipAt = now;
                }
                if (e.shiftKey) P.jumpGroup((e.key === 'ArrowRight' || k === 'd') ? 1 : -1);
                else P.stepMedia((e.key === 'ArrowRight' || k === 'd') ? 1 : -1, { quiet: e.repeat });
                return;
            }
            if (e.repeat) return;
            if (k !== 'h') P.resetImmersiveTimer();

            if (e.key === '?') el.helpModal.classList.add('open');
            else if (e.key === 'Escape' || k === 'b') {
                if (state.readerMode) P.toggleReaderMode();
                else P.closePlayer();
            } else if (k === 'v') P.toggleReaderMode();
            else if (k === 'i') P.toggleInfoHud();
            else if (e.key === ']') P.jumpGroup(1);
            else if (e.key === '[') P.jumpGroup(-1);
            else if (k === 's') P.reshuffleMix();
            else if (e.key === ' ' && !state.readerMode) { e.preventDefault(); el.btnTogglePlay.click(); }
            else if (k === 'y' || k === 'f') G.toggleFavoriteItem(state.currentIdx);
            else if (k === 'r') P.jumpRandom();
            else if (k === 'g') G.revealItem(state.items[state.currentIdx]);
            else if (k === 'm') el.btnVidMute.click();
            else if (k === 'z') P.toggleQuickZoom();
            else if (e.key === 'Backspace') { e.preventDefault(); P.stepHistoryBack(); }
            else if (k === 'c') P.cycleFitMode();
            else if (k === 'n') {
                el.btnAudioNext.click();
            } else if (e.key >= '1' && e.key <= '6') {
                const modeMap = {
                    '1': ['series_mix', '🎲 Случайные серии'],
                    '2': ['series_only', '📚 Только серии (2+)'],
                    '3': ['smart_semi', '✨ Полурандом (умный)'],
                    '4': ['time_burst', '🕒 Сессии по времени'],
                    '5': ['folder_mix', '📁 Микс по папкам'],
                    '6': ['random', '🔀 Случайно'],
                };
                const entry = modeMap[e.key];
                if (entry) {
                    setMix(entry[0]);
                    showToast(`Микс: ${entry[1]}`);
                }
            } else if (k === 'h') {
                state.uiForcedHidden = !state.uiForcedHidden;
                el.fxPopover.classList.remove('open');
                el.playerScreen.classList.toggle('hide-ui', state.uiForcedHidden);
                el.playerScreen.classList.toggle('zen-ui', state.uiForcedHidden);
                if (state.uiForcedHidden) document.body.style.cursor = 'none';
                else document.body.style.cursor = 'default';
            } else if (e.key === '+' || e.key === '=') {
                const cur = Number(prefs.speedSec);
                prefs.speedSec = Math.min(30, cur < 2 ? cur + 0.5 : cur + 1);
                el.speedInp.value = String(prefs.speedSec); el.speedVal.textContent = `${prefs.speedSec}s`;
                state.speedMs = prefs.speedSec * 1000; savePrefs();
                showToast(`Слайдшоу: ${prefs.speedSec} с`);
            } else if (e.key === '-') {
                const cur = Number(prefs.speedSec);
                prefs.speedSec = Math.max(0.5, cur <= 2 ? cur - 0.5 : cur - 1);
                el.speedInp.value = String(prefs.speedSec); el.speedVal.textContent = `${prefs.speedSec}s`;
                state.speedMs = prefs.speedSec * 1000; savePrefs();
                showToast(`Слайдшоу: ${prefs.speedSec} с`);
            }
        });
    }

    const gpLast = {};
    let gpRaf = null;
    function hasConnectedGamepad() {
        const pads = navigator.getGamepads ? navigator.getGamepads() : [];
        for (const gp of pads) if (gp) return true;
        return false;
    }
    function pollGamepads() {
        gpRaf = null;
        const pads = navigator.getGamepads ? navigator.getGamepads() : [];
        let anyConnected = false;
        for (const gp of pads) {
            if (!gp) continue;
            anyConnected = true;
            if (!inPlayer() || state.readerMode) continue;
            const tap = (idx, fn) => {
                const p = !!(gp.buttons[idx] && gp.buttons[idx].pressed);
                if (p && !gpLast[idx]) { P.resetImmersiveTimer(); fn(); }
                gpLast[idx] = p;
            };
            tap(0, () => el.btnTogglePlay.click());
            tap(1, () => P.closePlayer());
            tap(2, () => P.jumpRandom());
            tap(3, () => G.toggleFavoriteItem(state.currentIdx));
            tap(4, () => P.stepMedia(-1));
            tap(5, () => P.stepMedia(1));
        }
        if (anyConnected) gpRaf = requestAnimationFrame(pollGamepads);
    }
    function startGamepadPolling() {
        if (!gpRaf && hasConnectedGamepad()) gpRaf = requestAnimationFrame(pollGamepads);
    }
    window.addEventListener('gamepadconnected', startGamepadPolling);
    window.addEventListener('gamepaddisconnected', () => {
        if (!hasConnectedGamepad() && gpRaf) { cancelAnimationFrame(gpRaf); gpRaf = null; }
    });

    async function boot() {
        applyPrefsToUI();
        bindAllEvents();
        startGamepadPolling();
        try {
            await Promise.all([G.loadConfig(), G.loadPlaylist()]);
            loadAudioPlaylist();
        } catch (err) {
            el.gallery.innerHTML = '';
            const box = document.createElement('div');
            box.className = 'empty-state';
            box.innerHTML = '<h3>Ошибка подключения к серверу</h3><p></p>';
            box.querySelector('p').textContent = String(err.message || err);
            el.gallery.appendChild(box);
        }
    }

    window.addEventListener('DOMContentLoaded', boot);
})();
