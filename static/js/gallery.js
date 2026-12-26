(() => {
    'use strict';

    const C = window.NexusCore;
    const { state, el, prefs, fmtNum, fmtBytes, fmtMonth, mediaUrl, relUrl, showToast, fetchJson, decodeCompactPayload, prefetchThumbBatch, inPlayer, PAGE_SIZE, MIX_MODES } = C;

    function syncReshuffleButtons() {
        const show = MIX_MODES.has(el.sortSel.value);
        el.btnReshuffle.style.display = show ? 'inline-flex' : 'none';
        el.btnPlayerReshuffle.style.display = show ? 'inline-flex' : 'none';
        el.sortSel.classList.toggle('mix-active', show);
        el.playerSortSel.classList.toggle('mix-active', show);
    }

    function syncActiveGroupPill() {
        if (state.activeGroupKey) {
            el.activeGroupPill.style.display = 'inline-flex';
            el.activeGroupPill.textContent = `Серия: ${state.activeGroupLabel || state.activeGroupKey} ✕`;
        } else {
            el.activeGroupPill.style.display = 'none';
        }
    }

    function updateResumePill() {
        const r = C.loadResume();
        if (!r || !r.rel || inPlayer()) {
            el.resumePill.style.display = 'none';
            return;
        }
        el.resumePill.style.display = 'inline-flex';
        const shortName = r.name.length > 28 ? r.name.slice(0, 27) + '…' : r.name;
        el.resumePill.textContent = `▶ Продолжить: ${shortName}`;
        el.resumePill.onclick = async () => {
            if (r.folder && Array.from(el.folderSel.options).some((o) => o.value === r.folder)) {
                el.folderSel.value = r.folder;
            }
            if (r.sort) {
                el.sortSel.value = r.sort;
                el.playerSortSel.value = r.sort;
            }
            state.activeGroupKey = r.groupKey || '';
            state.activeGroupLabel = r.groupLabel || r.groupKey || '';
            await loadPlaylist({ openRel: r.rel });
        };
    }

    function renderFolderSelect(folders, preferred) {
        el.folderSel.innerHTML = '';
        const mainGroup = [];
        const nonEmptyDirs = [];
        const emptyDirs = [];
        for (const f of folders) {
            if (f.kind !== 'dir') mainGroup.push(f);
            else if (f.count > 0) nonEmptyDirs.push(f);
            else emptyDirs.push(f);
        }

        const makeOpt = (f) => {
            const opt = document.createElement('option');
            opt.value = f.value;
            if (f.kind === 'dir') {
                const pad = f.depth > 0 ? '\u00A0\u00A0'.repeat(f.depth) + '└ ' : '';
                const extra = (f.direct_count !== undefined && f.direct_count < f.count)
                    ? ` (${fmtNum(f.count)}, внутри)`
                    : ` (${fmtNum(f.count)})`;
                opt.textContent = `${pad}${f.label}${extra}`;
                opt.title = f.full_path || f.label;
            } else {
                const icon = f.kind === 'fav' ? '♥ ' : f.kind === 'all' ? '✦ ' : '• ';
                opt.textContent = `${icon}${f.label} (${fmtNum(f.count)})`;
            }
            return opt;
        };

        for (const f of mainGroup) el.folderSel.appendChild(makeOpt(f));
        if (nonEmptyDirs.length) {
            const og = document.createElement('optgroup');
            og.label = `Подпапки (${nonEmptyDirs.length})`;
            for (const f of nonEmptyDirs) og.appendChild(makeOpt(f));
            el.folderSel.appendChild(og);
        }
        if (emptyDirs.length) {
            const og = document.createElement('optgroup');
            og.label = `Пустые папки (${emptyDirs.length})`;
            for (const f of emptyDirs) og.appendChild(makeOpt(f));
            el.folderSel.appendChild(og);
        }
        const exists = Array.from(el.folderSel.options).some((o) => o.value === preferred);
        el.folderSel.value = exists ? preferred : '__all__';
    }

    function renderRecentDirs(dirs, currentDir) {
        el.recentList.innerHTML = '';
        for (const dir of dirs) {
            const btn = document.createElement('button');
            btn.className = 'recent-item' + (dir.toLowerCase() === currentDir.toLowerCase() ? ' current' : '');
            const label = document.createElement('span');
            label.textContent = dir;
            btn.appendChild(label);
            btn.title = dir;
            btn.onclick = () => { el.newPathInp.value = dir; };
            el.recentList.appendChild(btn);
        }
    }

    function pluralRu(n, one, few, many) {
        const mod10 = n % 10;
        const mod100 = n % 100;
        if (mod10 === 1 && mod100 !== 11) return one;
        if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
        return many;
    }

    function renderStats(stats) {
        if (!stats) return;
        const parts = [`${fmtNum(stats.folders_count)} ${pluralRu(stats.folders_count, 'папка', 'папки', 'папок')}`, `фото ${fmtNum(stats.images)}`, `видео ${fmtNum(stats.videos)}`];
        if (stats.gifs > 0) parts.push(`GIF ${fmtNum(stats.gifs)}`);
        if (stats.series_count > 0) parts.push(`${fmtNum(stats.series_count)} ${pluralRu(stats.series_count, 'серия', 'серии', 'серий')}`);
        parts.push(fmtBytes(stats.total_size));
        if (stats.scan_ms) parts.push(`${(stats.scan_ms / 1000).toFixed(2)} с`);
        el.statsDetail.textContent = '· ' + parts.join(' · ');
    }

    function updateCacheInfoUI(thumbsCached, statsTotal, prewarm, staleJpg) {
        const total = statsTotal || (state.config && state.config.stats && state.config.stats.total) || 0;
        let text = total ? `Готово: ${fmtNum(thumbsCached)} из ${fmtNum(total)}` : `Готово: ${fmtNum(thumbsCached)}`;
        if (staleJpg && staleJpg.count > 0) {
            text += ` · старых JPG: ${fmtNum(staleJpg.count)} (${fmtBytes(staleJpg.bytes)})`;
            el.btnCleanStale.style.display = 'inline-flex';
        } else if (staleJpg) {
            el.btnCleanStale.style.display = 'none';
        }
        el.modalCacheInfo.textContent = text;
        const running = !!(prewarm && prewarm.running);
        el.btnPrewarmToggle.textContent = running ? '⏹ Стоп' : '⚡ Прогреть';
        if (running && prewarm.total > 0) {
            const pct = Math.min(100, Math.round((prewarm.done / prewarm.total) * 100));
            el.prewarmPill.style.display = 'inline-flex';
            el.prewarmPill.textContent = `Кэш: ${fmtNum(prewarm.done)}/${fmtNum(prewarm.total)} (${pct}%)`;
            startPrewarmPolling();
        } else {
            el.prewarmPill.style.display = 'none';
        }
    }

    function updateDupInfoUI(dups) {
        if (!dups) return;
        if (dups.running) {
            const pct = dups.total > 0 ? Math.round((dups.done / dups.total) * 100) : 0;
            const stageTxt = dups.stage === 'full' ? 'Полная проверка' : 'Частичный хэш';
            el.modalDupInfo.textContent = `${stageTxt}: ${fmtNum(dups.done)} / ${fmtNum(dups.total)} (${pct}%)`;
            el.dupsPill.style.display = 'inline-flex';
            el.dupsPill.textContent = `Дубликаты: ${pct}%`;
            el.btnDupScan.disabled = true;
            el.btnDupOpen.style.display = 'none';
            el.rowHideDups.style.display = 'none';
            startDupPolling();
        } else if (dups.ready) {
            el.dupsPill.style.display = 'none';
            el.btnDupScan.disabled = false;
            el.btnDupScan.textContent = '↻ Перепроверить';
            if (dups.groups_count > 0) {
                el.modalDupInfo.textContent = `${fmtNum(dups.groups_count)} ${pluralRu(dups.groups_count, 'группа', 'группы', 'групп')} · ${fmtNum(dups.dup_files)} ${pluralRu(dups.dup_files, 'копия', 'копии', 'копий')} · можно освободить ${fmtBytes(dups.reclaimable_bytes)}`;
                el.btnDupOpen.style.display = 'inline-flex';
                el.rowHideDups.style.display = 'flex';
            } else {
                el.modalDupInfo.textContent = `Точных дубликатов не найдено (${dups.scan_ms} мс)`;
                el.btnDupOpen.style.display = 'none';
                el.rowHideDups.style.display = 'none';
            }
        } else {
            el.dupsPill.style.display = 'none';
            el.btnDupScan.disabled = false;
            el.btnDupScan.textContent = '🔎 Найти';
            el.btnDupOpen.style.display = 'none';
            el.rowHideDups.style.display = 'none';
        }
    }

    function startPrewarmPolling() {
        if (state.prewarmPollTimer) return;
        state.prewarmPollTimer = setInterval(async () => {
            try {
                const s = await fetchJson('/api/status');
                updateCacheInfoUI(s.thumbs_cached, s.stats && s.stats.total, s.prewarm, null);
                if (!s.prewarm || !s.prewarm.running) {
                    clearInterval(state.prewarmPollTimer);
                    state.prewarmPollTimer = null;
                    showToast('Прогрев кэша миниатюр завершён');
                }
            } catch {
                clearInterval(state.prewarmPollTimer);
                state.prewarmPollTimer = null;
            }
        }, 1200);
    }

    function startDupPolling() {
        if (state.dupPollTimer) return;
        state.dupPollTimer = setInterval(async () => {
            try {
                const s = await fetchJson('/api/status');
                updateDupInfoUI(s.dups);
                if (!s.dups || !s.dups.running) {
                    clearInterval(state.dupPollTimer);
                    state.dupPollTimer = null;
                    if (s.dups && s.dups.ready) {
                        showToast(`Найдено ${fmtNum(s.dups.groups_count)} ${pluralRu(s.dups.groups_count, 'группа', 'группы', 'групп')} дубликатов (${fmtBytes(s.dups.reclaimable_bytes)})`);
                    }
                }
            } catch {
                clearInterval(state.dupPollTimer);
                state.dupPollTimer = null;
            }
        }, 900);
    }

    function startFlowPolling() {
        if (state.flowPollTimer) return;
        state.flowPollTimer = setInterval(async () => {
            try {
                const s = await fetchJson('/api/status');
                if (s.color_job && s.color_job.running) {
                    el.flowPill.style.display = 'inline-flex';
                    el.flowPill.textContent = `Flow: ${fmtNum(s.color_job.done)} / ${fmtNum(s.color_job.total)}`;
                } else {
                    el.flowPill.style.display = 'none';
                    clearInterval(state.flowPollTimer);
                    state.flowPollTimer = null;
                    if (el.sortSel.value === 'flow') loadPlaylist();
                }
            } catch {
                clearInterval(state.flowPollTimer);
                state.flowPollTimer = null;
            }
        }, 1400);
    }

    async function loadConfig(preserveFolder = false) {
        const prevFolder = preserveFolder ? el.folderSel.value : '__all__';
        const d = await fetchJson('/api/config');
        state.config = d;
        state.baseDir = d.current_dir;
        el.dirLabel.textContent = d.current_dir;
        el.dirLabel.title = `Открыть в проводнике: ${d.current_dir}`;
        el.chkSubfolders.checked = !!d.include_subfolders;
        el.newPathInp.value = d.current_dir;
        renderFolderSelect(d.folders, prevFolder);
        renderRecentDirs(d.recent_dirs || [], d.current_dir);
        renderStats(d.stats);
        updateCacheInfoUI(d.thumbs_cached || 0, d.stats && d.stats.total, d.prewarm, d.stale_jpg);
        updateDupInfoUI(d.dups);
        updateResumePill();
        if (d.color_job && d.color_job.running) startFlowPolling();
    }

    function applyPlaylistData(d, keepIdxPath, shouldRender) {
        state.scope = d.scope || 'base';
        state.baseDir = d.base_dir || state.baseDir;
        state.items = decodeCompactPayload(d);
        state.totalItemsHint = d.total;
        state.visitHistory = [];
        state.shuffleQueue = [];
        state.favOverrides = new Map();
        el.totalCount.textContent = fmtNum(d.total);
        if (d.subfolder_count > 0) {
            el.subCountPill.style.display = 'inline-flex';
            el.subCountPill.textContent = `в подпапках: ${fmtNum(d.subfolder_count)}`;
        } else {
            el.subCountPill.style.display = 'none';
        }
        if (d.color_job && d.color_job.running) startFlowPolling();
        else el.flowPill.style.display = 'none';

        if (keepIdxPath) {
            const newIdx = state.items.findIndex((x) => x.rel === keepIdxPath);
            state.currentIdx = newIdx >= 0 ? newIdx : 0;
            if (window.NexusPlayer) {
                window.NexusPlayer.updateNowPlaying();
                window.NexusPlayer.renderFilmstrip();
            }
        } else if (shouldRender) {
            resetAndRenderGallery();
            prefetchThumbBatch(state.items.slice(0, PAGE_SIZE), true);
        }
    }

    async function loadPlaylist(opts = {}) {
        const keepIdxPath = opts.keepPath || null;
        const myGen = ++state.loadGen;
        if (state.playlistAbort) state.playlistAbort.abort();
        const controller = new AbortController();
        state.playlistAbort = controller;

        const sortVal = el.sortSel.value || 'newest';
        syncReshuffleButtons();
        syncActiveGroupPill();

        const baseParams = new URLSearchParams({
            folder: el.folderSel.value || '__all__',
            sort: sortVal,
            kind: state.kindFilter,
            q: state.searchQuery,
            subfolders: el.chkSubfolders.checked ? '1' : '0',
            fmt: 'compact',
        });
        if (MIX_MODES.has(sortVal)) baseParams.set('seed', String(state.mixSeed));
        if (state.activeGroupKey) baseParams.set('group_key', state.activeGroupKey);
        if (prefs.hideDups) baseParams.set('hide_dups', '1');
        if (opts.refresh) baseParams.set('refresh', '1');

        const needFullImmediately = !!keepIdxPath || !!opts.openRel || el.groupSel.value !== 'none';

        if (!keepIdxPath && !opts.openRel) {
            el.gallery.innerHTML = '<div class="empty-state"><p>Загрузка...</p></div>';
            el.loadMoreBar.style.display = 'none';
        }

        try {
            if (needFullImmediately) {
                const p = fetchJson('/api/playlist?' + baseParams.toString(), { signal: controller.signal });
                state.fullLoadPromise = p;
                const d = await p;
                if (myGen !== state.loadGen) return;
                applyPlaylistData(d, keepIdxPath, true);
                if (opts.startAtZero && state.items.length) {
                    if (opts.reader) window.NexusPlayer.openReaderFromList();
                    else window.NexusPlayer.startPlay(0, opts.autoPlay !== false);
                } else if (opts.openRel) {
                    const idx = state.items.findIndex((x) => x.rel === opts.openRel);
                    if (idx >= 0) window.NexusPlayer.startPlay(idx, false);
                    else showToast('Файл не найден в текущем списке', true);
                }
                return;
            }

            const firstParams = new URLSearchParams(baseParams);
            firstParams.set('offset', '0');
            firstParams.set('limit', String(PAGE_SIZE));
            const first = await fetchJson('/api/playlist?' + firstParams.toString(), { signal: controller.signal });
            if (myGen !== state.loadGen) return;
            applyPlaylistData(first, null, true);
            if (opts.startAtZero && state.items.length) {
                if (opts.reader) window.NexusPlayer.openReaderFromList();
                else window.NexusPlayer.startPlay(0, opts.autoPlay !== false);
            }

            if (first.total <= (first.rows ? first.rows.length : 0)) {
                state.fullLoadPromise = Promise.resolve(first);
                return;
            }

            const fullP = fetchJson('/api/playlist?' + baseParams.toString(), { signal: controller.signal })
                .then((fullData) => {
                    if (myGen !== state.loadGen) return fullData;
                    const fullItems = decodeCompactPayload(fullData);
                    if (state.favOverrides && state.favOverrides.size > 0) {
                        for (let i = 0; i < fullItems.length; i++) {
                            const ov = state.favOverrides.get(fullItems[i].rel);
                            if (ov !== undefined) fullItems[i].fav = ov;
                        }
                    }
                    state.favOverrides = null;
                    state.items = fullItems;
                    state.totalItemsHint = fullData.total;
                    updateLoadMoreUI();
                    if (inPlayer()) {
                        window.NexusPlayer.updateNowPlaying();
                        window.NexusPlayer.renderFilmstrip();
                        window.NexusPlayer.preloadAround(state.currentIdx);
                    } else {
                        prefetchThumbBatch(fullItems.slice(state.renderedCount, state.renderedCount + PAGE_SIZE), false);
                        if (el.loadMoreBar.style.display !== 'none') {
                            const rect = el.loadMoreBar.getBoundingClientRect();
                            if (rect.top < window.innerHeight + 600) appendNextPage();
                        }
                    }
                    return fullData;
                })
                .catch(() => null);
            state.fullLoadPromise = fullP;
        } catch (err) {
            if (err && err.name === 'AbortError') return;
            showToast('Ошибка загрузки: ' + (err.message || err), true);
        }
    }

    function updateLoadMoreUI() {
        const totalLen = state.displayEntries ? state.displayEntries.length : Math.max(state.items.length, state.totalItemsHint);
        const remaining = totalLen - state.renderedCount;
        if (remaining > 0) {
            el.loadMoreBar.style.display = 'flex';
            el.loadMoreStatus.textContent = `Отображено ${fmtNum(state.renderedCount)} из ${fmtNum(totalLen)} (осталось ${fmtNum(remaining)})`;
            el.btnLoadMore.textContent = `Показать ещё ${Math.min(PAGE_SIZE, remaining)}`;
        } else {
            el.loadMoreBar.style.display = 'none';
        }
    }

    function groupKeyForItem(item) {
        const mode = el.groupSel.value;
        if (mode === 'series') return item.gl || 'Одиночные кадры';
        if (mode === 'folder') return item.folder || 'Корень папки';
        if (mode === 'date') return fmtMonth(item.time);
        if (mode === 'type') {
            if (item.kind === 'video') return 'Видео';
            if (item.kind === 'gif') return 'GIF анимация';
            return 'Изображения';
        }
        return null;
    }

    function resetAndRenderGallery() {
        el.gallery.innerHTML = '';
        state.renderedCount = 0;
        state.lastRenderedGroup = null;
        state.lastGroupGridEl = null;
        state.groupCounts = null;
        state.displayEntries = null;

        if (!state.items.length) {
            el.loadMoreBar.style.display = 'none';
            const empty = document.createElement('div');
            empty.className = 'empty-state';
            empty.innerHTML = '<h3>Ничего не найдено</h3><p>Сбрось поиск, фильтр типа или выбери другую папку.</p>';
            el.gallery.appendChild(empty);
            return;
        }
        const groupMode = el.groupSel.value;
        if (groupMode !== 'none') {
            const buckets = new Map();
            const counts = new Map();
            for (let i = 0; i < state.items.length; i++) {
                const it = state.items[i];
                const k = groupKeyForItem(it);
                if (!buckets.has(k)) buckets.set(k, []);
                buckets.get(k).push({ item: it, origIdx: i });
                counts.set(k, (counts.get(k) || 0) + 1);
            }
            const entries = [];
            const keys = Array.from(buckets.keys());
            if (groupMode === 'series') {
                keys.sort((a, b) => {
                    if (a === 'Одиночные кадры') return 1;
                    if (b === 'Одиночные кадры') return -1;
                    return (counts.get(b) || 0) - (counts.get(a) || 0) || a.localeCompare(b, 'ru');
                });
            } else if (groupMode === 'folder') {
                keys.sort((a, b) => {
                    if (a === 'Корень папки') return 1;
                    if (b === 'Корень папки') return -1;
                    return a.localeCompare(b, 'ru');
                });
            } else if (groupMode === 'type') {
                const order = { 'Изображения': 0, 'GIF анимация': 1, 'Видео': 2 };
                keys.sort((a, b) => (order[a] ?? 9) - (order[b] ?? 9));
            }
            for (const k of keys) for (const pair of buckets.get(k)) entries.push(pair);
            state.displayEntries = entries;
            state.groupCounts = counts;
        }
        appendNextPage();
    }

    function appendNextPage() {
        const totalLen = state.displayEntries ? state.displayEntries.length : state.items.length;
        if (state.renderedCount >= totalLen) {
            el.loadMoreBar.style.display = 'none';
            return;
        }
        const groupMode = el.groupSel.value;
        const end = Math.min(totalLen, state.renderedCount + PAGE_SIZE);
        const frag = document.createDocumentFragment();
        let tilesFrag = document.createDocumentFragment();
        let currentGrid = state.lastGroupGridEl;

        if (groupMode === 'none' && !currentGrid) {
            currentGrid = document.createElement('div');
            currentGrid.className = 'grid-container';
            frag.appendChild(currentGrid);
        }

        const groupCounts = state.groupCounts;
        for (let i = state.renderedCount; i < end; i++) {
            const item = state.displayEntries ? state.displayEntries[i].item : state.items[i];
            const origIdx = state.displayEntries ? state.displayEntries[i].origIdx : i;
            if (groupMode !== 'none') {
                const gKey = groupKeyForItem(item);
                if (gKey !== state.lastRenderedGroup || !currentGrid) {
                    if (currentGrid && tilesFrag.childNodes.length) {
                        currentGrid.appendChild(tilesFrag);
                        tilesFrag = document.createDocumentFragment();
                    }
                    state.lastRenderedGroup = gKey;
                    const header = document.createElement('div');
                    const isSeriesClick = groupMode === 'series' && !!item.gk;
                    const isFolderClick = groupMode === 'folder' && !!item.folder;
                    header.className = 'group-header' + ((isFolderClick || isSeriesClick) ? ' clickable' : '');
                    const title = document.createElement('span');
                    title.className = 'group-title';
                    title.textContent = (groupMode === 'folder' ? '📁 ' : isSeriesClick ? '📚 ' : '') + gKey;
                    const cnt = document.createElement('span');
                    cnt.className = 'group-count';
                    cnt.textContent = `${fmtNum(groupCounts ? groupCounts.get(gKey) : 0)} шт.`;
                    header.append(title, cnt);
                    if (isFolderClick) {
                        header.title = 'Показать только эту папку';
                        header.onclick = () => {
                            state.activeGroupKey = '';
                            el.folderSel.value = item.folder;
                            loadPlaylist();
                        };
                    } else if (isSeriesClick) {
                        header.title = 'Открыть только эту серию';
                        header.onclick = () => {
                            state.activeGroupKey = item.gk;
                            state.activeGroupLabel = item.gl || gKey;
                            loadPlaylist();
                        };
                    }
                    frag.appendChild(header);
                    currentGrid = document.createElement('div');
                    currentGrid.className = 'grid-container';
                    frag.appendChild(currentGrid);
                }
            }
            tilesFrag.appendChild(createTileElement(item, origIdx));
        }

        if (currentGrid && tilesFrag.childNodes.length) currentGrid.appendChild(tilesFrag);
        if (frag.childNodes.length) el.gallery.appendChild(frag);
        state.lastGroupGridEl = currentGrid;
        state.renderedCount = end;
        updateLoadMoreUI();
        if (!state.displayEntries && state.items.length > end) {
            prefetchThumbBatch(state.items.slice(end, end + PAGE_SIZE), false);
        }
    }

    function createTileElement(item, index) {
        const tile = document.createElement('div');
        tile.className = 'grid-item';
        tile.onclick = () => window.NexusPlayer.startPlay(index, false);

        const img = document.createElement('img');
        img.loading = index < 18 ? 'eager' : 'lazy';
        img.decoding = 'async';
        if (index < 18) img.fetchPriority = 'high';
        img.alt = item.name;
        img.src = mediaUrl(item, '/media/thumbnail');
        img.onerror = () => {
            img.remove();
            const fb = document.createElement('div');
            fb.className = 'tile-fallback';
            const ic = document.createElement('div');
            ic.className = 'ext-icon';
            ic.textContent = item.ext.replace('.', '').toUpperCase() || 'FILE';
            const nm = document.createElement('div');
            nm.textContent = item.name.slice(0, 60);
            fb.append(ic, nm);
            tile.appendChild(fb);
        };
        tile.appendChild(img);

        const actions = document.createElement('div');
        actions.className = 'tile-top-left';
        const favBtn = document.createElement('button');
        favBtn.className = 'tile-action' + (item.fav ? ' pinned' : '');
        favBtn.textContent = item.fav ? '❤' : '🤍';
        favBtn.title = state.scope === 'fav' ? 'Убрать из избранного' : (item.fav ? 'Убрать из избранного' : 'В избранное');
        favBtn.onclick = async (e) => {
            e.stopPropagation();
            await toggleFavoriteItem(index, favBtn);
        };
        actions.appendChild(favBtn);

        if (state.config && state.config.is_local) {
            const revBtn = document.createElement('button');
            revBtn.className = 'tile-action';
            revBtn.textContent = '📂';
            revBtn.title = 'Показать в проводнике';
            revBtn.onclick = (e) => { e.stopPropagation(); revealItem(item); };
            actions.appendChild(revBtn);
        }
        tile.appendChild(actions);

        if (item.kind === 'video' || item.kind === 'gif' || item.ext === '.avif') {
            const badge = document.createElement('span');
            badge.className = 'type-badge ' + (item.kind === 'video' ? 'video' : item.kind === 'gif' ? 'gif' : 'avif');
            badge.textContent = item.kind === 'video' ? 'ВИДЕО' : item.kind === 'gif' ? 'GIF' : 'AVIF';
            tile.appendChild(badge);
        }
        if (el.groupSel.value === 'none' && item.gt >= 2) {
            const sb = document.createElement('span');
            sb.className = 'series-badge';
            sb.textContent = item.gp ? `${item.gp}/${item.gt}` : `${item.gt} стр.`;
            sb.title = item.gl || '';
            tile.appendChild(sb);
        }

        const cap = document.createElement('div');
        cap.className = 'tile-caption';
        const cName = document.createElement('div');
        cName.className = 'cap-name';
        cName.textContent = item.name;
        cap.appendChild(cName);
        if (item.folder) {
            const cFolder = document.createElement('div');
            cFolder.className = 'cap-folder';
            cFolder.textContent = item.folder;
            cap.appendChild(cFolder);
        }
        tile.appendChild(cap);
        return tile;
    }

    const favInflight = new Set();
    async function toggleFavoriteItem(index, btnEl = null) {
        const item = state.items[index];
        if (!item) return;
        const flightKey = `${state.scope}:${item.rel}`;
        if (favInflight.has(flightKey)) return;
        favInflight.add(flightKey);
        try {
            const d = await fetchJson('/api/favorite', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ scope: state.scope, rel: item.rel, mode: 'toggle' }),
            });
            item.fav = !!d.fav;
            if (state.favOverrides) state.favOverrides.set(item.rel, item.fav);
            if (btnEl) {
                btnEl.classList.toggle('pinned', item.fav);
                btnEl.textContent = item.fav ? '❤' : '🤍';
            }
            if (index === state.currentIdx && window.NexusPlayer) window.NexusPlayer.updateFavButtonUI();
            if (typeof d.fav_count === 'number') {
                const favOpt = Array.from(el.folderSel.options).find((o) => o.value === '__fav__');
                if (favOpt) favOpt.textContent = `♥ Избранное (${fmtNum(d.fav_count)})`;
                if (state.config) state.config.fav_count = d.fav_count;
            }
            showToast(d.msg);
            if (d.removed && state.scope === 'fav') {
                state.items.splice(index, 1);
                el.totalCount.textContent = fmtNum(state.items.length);
                if (inPlayer()) {
                    if (!state.items.length) window.NexusPlayer.closePlayer();
                    else window.NexusPlayer.playMedia(Math.min(index, state.items.length - 1));
                } else {
                    resetAndRenderGallery();
                }
            }
        } catch (err) {
            showToast('Ошибка избранного: ' + (err.message || err), true);
        } finally {
            favInflight.delete(flightKey);
        }
    }

    async function revealItem(item, scopeOverride) {
        if (!item) return;
        try {
            await fetchJson('/api/reveal', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ scope: scopeOverride || state.scope, rel: item.rel }),
            });
        } catch (err) {
            showToast('Не удалось открыть проводник: ' + (err.message || err), true);
        }
    }

    async function openDirInExplorer(relDir = '') {
        try {
            await fetchJson('/api/reveal', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ is_dir: true, rel: relDir }),
            });
        } catch (err) {
            showToast('Не удалось открыть папку: ' + (err.message || err), true);
        }
    }

    // === Каталог серий / альбомов ===
    const seriesState = { kind: 'all', offset: 0, total: 0, timer: null };
    async function loadSeriesCatalog(reset = true) {
        if (reset) {
            seriesState.offset = 0;
            el.seriesGrid.innerHTML = '<div class="empty-state"><p>Загрузка серий...</p></div>';
        }
        const params = new URLSearchParams({
            kind: seriesState.kind,
            q: el.seriesSearchInp.value.trim(),
            sort: el.seriesSortSel.value,
            offset: String(seriesState.offset),
            limit: '60',
        });
        try {
            const d = await fetchJson('/api/series_catalog?' + params.toString());
            seriesState.total = d.total;
            el.seriesTotalBadge.textContent = fmtNum(d.total);
            if (reset) el.seriesGrid.innerHTML = '';
            if (!d.items.length && reset) {
                el.seriesGrid.innerHTML = '<div class="empty-state"><p>Серии не найдены.</p></div>';
                el.seriesMore.style.display = 'none';
                return;
            }
            const frag = document.createDocumentFragment();
            for (const s of d.items) {
                const card = document.createElement('div');
                card.className = 'series-card';
                const cover = document.createElement('div');
                cover.className = 'series-cover';
                const img = document.createElement('img');
                img.loading = 'lazy';
                img.decoding = 'async';
                img.src = relUrl(s.cover_rel, '/media/thumbnail', 'base');
                img.alt = s.label;
                img.onerror = () => {
                    img.remove();
                    const fb = document.createElement('div');
                    fb.className = 'tile-fallback compact';
                    const ic = document.createElement('div');
                    ic.className = 'ext-icon';
                    ic.textContent = (s.cover_ext || 'FILE').replace('.', '').toUpperCase();
                    fb.appendChild(ic);
                    cover.prepend(fb);
                };
                const pill = document.createElement('span');
                pill.className = 'series-count-pill';
                pill.textContent = `${fmtNum(s.count)} стр.`;
                cover.append(img, pill);

                const meta = document.createElement('div');
                meta.className = 'series-meta';
                const title = document.createElement('div');
                title.className = 'series-title';
                title.textContent = s.label;
                title.title = s.label;
                const actions = document.createElement('div');
                actions.className = 'series-actions';
                const sz = document.createElement('span');
                sz.textContent = fmtBytes(s.size);
                const btns = document.createElement('div');
                btns.className = 'series-btn-row';
                const playBtn = document.createElement('button');
                playBtn.className = 'btn-compact';
                playBtn.style.height = '24px';
                playBtn.textContent = '▶';
                playBtn.title = 'Запустить слайдшоу серии';
                playBtn.onclick = (e) => {
                    e.stopPropagation();
                    openSeries(s.key, s.label, false, true);
                };
                const readBtn = document.createElement('button');
                readBtn.className = 'btn-compact';
                readBtn.style.height = '24px';
                readBtn.textContent = '📜 Читать';
                readBtn.onclick = (e) => {
                    e.stopPropagation();
                    openSeries(s.key, s.label, true, false);
                };
                btns.append(playBtn, readBtn);
                actions.append(sz, btns);
                meta.append(title, actions);
                card.append(cover, meta);
                card.onclick = () => openSeries(s.key, s.label, false);
                frag.appendChild(card);
            }
            el.seriesGrid.appendChild(frag);
            seriesState.offset += d.items.length;
            el.seriesMore.style.display = seriesState.offset < seriesState.total ? 'flex' : 'none';
            if (el.seriesMore.style.display === 'flex') {
                el.btnSeriesMore.textContent = `Показать ещё (${fmtNum(seriesState.total - seriesState.offset)})`;
            }
        } catch (err) {
            showToast('Ошибка серий: ' + (err.message || err), true);
        }
    }

    function openSeriesModal() {
        el.seriesModal.classList.add('open');
        loadSeriesCatalog(true);
        el.seriesSearchInp.focus();
    }

    async function openSeries(groupKey, label, asReader = false, autoPlay = false) {
        el.seriesModal.classList.remove('open');
        el.folderSel.value = '__all__';
        state.activeGroupKey = groupKey;
        state.activeGroupLabel = label || groupKey;
        if (asReader) {
            await loadPlaylist({ startAtZero: true, reader: true, autoPlay: false });
        } else if (autoPlay) {
            await loadPlaylist({ startAtZero: true, reader: false, autoPlay: true });
        } else {
            await loadPlaylist();
        }
    }

    // === Окно дубликатов ===
    const dupState = { offset: 0, totalGroups: 0, filteredGroups: 0, filter: 'all', loading: false };
    function updateDupFilterCounts(counts) {
        if (!counts || !el.dupsFilter) return;
        const labels = {
            all: 'Все',
            copy: 'С «- Copy»',
            cross_dir: 'Разные папки',
            same_dir: 'В одной папке',
        };
        el.dupsFilter.querySelectorAll('button[data-dfilter]').forEach((b) => {
            const key = b.dataset.dfilter;
            const c = counts[key];
            b.textContent = c !== undefined ? `${labels[key] || key} (${fmtNum(c)})` : (labels[key] || key);
            b.classList.toggle('active', key === dupState.filter);
        });
    }
    async function loadDuplicatesPage(reset = false) {
        if (dupState.loading) return;
        dupState.loading = true;
        if (reset) {
            dupState.offset = 0;
            dupState.totalGroups = 0;
            dupState.filteredGroups = 0;
            el.dupsBody.innerHTML = '<div class="empty-state"><p>Загрузка групп дубликатов...</p></div>';
        }
        try {
            const q = new URLSearchParams({ limit: '60', offset: String(dupState.offset), filter: dupState.filter });
            const d = await fetchJson('/api/duplicates?' + q.toString());
            if (!d.ready) {
                el.dupsBody.innerHTML = '<div class="empty-state"><p>Сначала запусти поиск дубликатов в окне «Папка».</p></div>';
                return;
            }
            dupState.totalGroups = d.total_groups;
            dupState.filteredGroups = d.filtered_groups !== undefined ? d.filtered_groups : d.total_groups;
            updateDupFilterCounts(d.counts);
            el.dupsSummaryBadge.textContent = `${fmtNum(d.total_groups)} ${pluralRu(d.total_groups, 'группа', 'группы', 'групп')} · ${fmtBytes(d.reclaimable_bytes)}`;
            if (reset) el.dupsBody.innerHTML = '';
            const oldMore = el.dupsBody.querySelector('.dups-more-bar');
            if (oldMore) oldMore.remove();
            if (!d.groups.length && reset) {
                el.dupsBody.innerHTML = '<div class="empty-state"><p>По этому фильтру дубликатов нет.</p></div>';
                return;
            }
            const frag = document.createDocumentFragment();
            for (const g of d.groups) {
                const wrap = document.createElement('div');
                wrap.className = 'dup-group';
                const head = document.createElement('div');
                head.className = 'dup-group-head';
                const leftSpan = document.createElement('span');
                leftSpan.append(document.createTextNode(`${g.items.length} одинаковых ${pluralRu(g.items.length, 'файл', 'файла', 'файлов')} по `));
                const szStrong = document.createElement('strong');
                szStrong.textContent = fmtBytes(g.size);
                leftSpan.appendChild(szStrong);
                const rightSpan = document.createElement('span');
                rightSpan.append(document.createTextNode('лишних: '));
                const recStrong = document.createElement('strong');
                recStrong.textContent = fmtBytes(g.reclaimable);
                rightSpan.appendChild(recStrong);
                head.append(leftSpan, rightSpan);

                const row = document.createElement('div');
                row.className = 'dup-row';
                for (const it of g.items) {
                    const card = document.createElement('div');
                    card.className = 'dup-item' + (it.keep ? ' keep' : '');
                    const img = document.createElement('img');
                    img.loading = 'lazy';
                    img.decoding = 'async';
                    img.title = 'Открыть в плеере для сравнения';
                    img.src = relUrl(it.rel, '/media/thumbnail', 'base');
                    img.onerror = () => {
                        img.remove();
                        const fb = document.createElement('div');
                        fb.className = 'tile-fallback compact';
                        const ic = document.createElement('div');
                        ic.className = 'ext-icon';
                        ic.textContent = (it.ext || 'FILE').replace('.', '').toUpperCase();
                        fb.appendChild(ic);
                        card.prepend(fb);
                    };
                    img.onclick = async () => {
                        el.dupsModal.classList.remove('open');
                        el.folderModal.classList.remove('open');
                        if (!it.keep && prefs.hideDups) {
                            prefs.hideDups = false;
                            el.chkHideDups.checked = false;
                            C.savePrefs();
                            showToast('Показ дубликатов включён для предпросмотра');
                        }
                        state.activeGroupKey = '';
                        state.activeGroupLabel = '';
                        state.kindFilter = 'all';
                        state.searchQuery = '';
                        el.searchInp.value = '';
                        el.searchClear.classList.remove('visible');
                        el.kindFilter.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b.dataset.kind === 'all'));
                        el.folderSel.value = '__all__';
                        await loadPlaylist({ openRel: it.rel });
                    };
                    const info = document.createElement('div');
                    info.className = 'dup-item-info';
                    const nm = document.createElement('div');
                    nm.className = 'dup-item-name';
                    nm.textContent = (it.keep ? '★ ' : '') + it.name;
                    nm.title = it.rel;
                    const fld = document.createElement('div');
                    fld.className = 'dup-item-folder';
                    fld.textContent = it.folder ? `📂 ${it.folder}` : '📂 Корень';
                    fld.title = it.folder || 'Корень папки';
                    const btn = document.createElement('button');
                    btn.className = 'btn-compact';
                    btn.style.height = '24px';
                    btn.textContent = '📂 В проводнике';
                    btn.onclick = () => revealItem(it, 'base');
                    info.append(nm, fld, btn);
                    card.append(img, info);
                    row.appendChild(card);
                }
                wrap.append(head, row);
                frag.appendChild(wrap);
            }
            dupState.offset += d.groups.length;
            if (dupState.offset < dupState.filteredGroups) {
                const moreBar = document.createElement('div');
                moreBar.className = 'load-more-bar dups-more-bar';
                const moreBtn = document.createElement('button');
                moreBtn.textContent = `Показать ещё (${fmtNum(dupState.filteredGroups - dupState.offset)} ${pluralRu(dupState.filteredGroups - dupState.offset, 'группа', 'группы', 'групп')})`;
                moreBtn.onclick = () => loadDuplicatesPage(false);
                moreBar.appendChild(moreBtn);
                frag.appendChild(moreBar);
            }
            el.dupsBody.appendChild(frag);
        } catch (err) {
            if (reset) el.dupsBody.innerHTML = '';
            showToast('Ошибка дубликатов: ' + (err.message || err), true);
        } finally {
            dupState.loading = false;
        }
    }

    function openDuplicatesModal() {
        el.dupsModal.classList.add('open');
        loadDuplicatesPage(true);
    }

    const loadMoreObs = new IntersectionObserver((entries) => {
        if (entries.some((e) => e.isIntersecting) && !inPlayer()) appendNextPage();
    }, { root: el.galleryScreen, rootMargin: '600px 0px' });
    loadMoreObs.observe(el.loadMoreBar);

    window.NexusGallery = {
        loadConfig,
        loadPlaylist,
        resetAndRenderGallery,
        appendNextPage,
        toggleFavoriteItem,
        revealItem,
        openDirInExplorer,
        syncReshuffleButtons,
        syncActiveGroupPill,
        updateResumePill,
        updateCacheInfoUI,
        updateDupInfoUI,
        startPrewarmPolling,
        startDupPolling,
        openSeriesModal,
        openSeries,
        loadSeriesCatalog,
        seriesState,
        openDuplicatesModal,
        loadDuplicatesPage,
        dupState,
    };
})();
