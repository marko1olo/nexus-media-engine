(() => {
    'use strict';

    const PAGE_SIZE = 120;
    const FILMSTRIP_RADIUS = 38;
    const isLowMemDevice = (typeof navigator !== 'undefined' && navigator.deviceMemory && navigator.deviceMemory <= 4)
        || (typeof window !== 'undefined' && window.innerWidth <= 768);
    const DECODED_POOL_MAX = isLowMemDevice ? 6 : 14;
    const PREF_KEY = 'nexus_classic_prefs_v1';
    const RESUME_KEY = 'nexus_last_pos_v1';
    const MIX_MODES = new Set(['random', 'series_mix', 'series_only', 'folder_mix', 'time_burst', 'smart_semi']);

    const defaultPrefs = {
        tileSize: 220,
        speedSec: 5,
        bgVol: 35,
        vidVol: 100,
        sort: 'newest',
        group: 'none',
        ambilight: true,
        particles: true,
        kenburns: true,
        viz: true,
        shuffleNext: false,
        loopVid: false,
        fitMode: 'contain',
        audioDuck: true,
        transition: 'fade',
        vidSpeed: 1,
        readerWidth: 'auto',
        wheelFlip: false,
        hideDups: false,
    };

    function loadPrefs() {
        try {
            const raw = localStorage.getItem(PREF_KEY);
            const merged = raw ? { ...defaultPrefs, ...JSON.parse(raw) } : { ...defaultPrefs };
            if (!['contain', 'smart', 'cover'].includes(merged.fitMode)) {
                merged.fitMode = merged.coverFit ? 'cover' : 'contain';
            }
            return merged;
        } catch {
            return { ...defaultPrefs };
        }
    }

    const prefs = loadPrefs();

    function savePrefs() {
        try { localStorage.setItem(PREF_KEY, JSON.stringify(prefs)); } catch {}
    }

    function saveResume(item, sortMode, groupKey) {
        if (!item) return;
        try {
            localStorage.setItem(RESUME_KEY, JSON.stringify({
                rel: item.rel,
                name: item.name,
                scope: state.scope,
                folder: el.folderSel.value || '__all__',
                sort: sortMode,
                groupKey: groupKey || '',
                groupLabel: state.activeGroupLabel || groupKey || '',
                ts: Date.now(),
            }));
        } catch {}
    }

    function loadResume() {
        try {
            const raw = localStorage.getItem(RESUME_KEY);
            const obj = raw ? JSON.parse(raw) : null;
            return obj && obj.rel ? obj : null;
        } catch {
            return null;
        }
    }

    const state = {
        config: null,
        scope: 'base',
        baseDir: '',
        items: [],
        renderedCount: 0,
        lastRenderedGroup: null,
        lastGroupGridEl: null,
        groupCounts: null,
        displayEntries: null,
        kindFilter: 'all',
        searchQuery: '',
        currentIdx: 0,
        isPlaying: true,
        speedMs: prefs.speedSec * 1000,
        slideTimer: null,
        activeImgBuf: 1,
        activeVidBuf: 1,
        kbCounter: 0,
        bgPlaylist: [],
        bgIdx: 0,
        uiForcedHidden: false,
        readerMode: false,
        infoHudOpen: false,
        flowPollTimer: null,
        prewarmPollTimer: null,
        dupPollTimer: null,
        searchTimer: null,
        loadGen: 0,
        playlistAbort: null,
        fullLoadPromise: null,
        totalItemsHint: 0,
        mixSeed: Math.floor(Math.random() * 1_000_000_000),
        activeGroupKey: '',
        activeGroupLabel: '',
        playToken: 0,
        lastFlipAt: 0,
        lastKeyFlipAt: 0,
        lastDir: 1,
        shuffleQueue: [],
        favOverrides: null,
        fastFlipTimer: null,
        settleTimer: null,
        visitHistory: [],
    };

    const $ = (id) => document.getElementById(id);
    const el = {
        toastContainer: $('toast-container'),
        galleryScreen: $('gallery-screen'),
        playerScreen: $('player-screen'),
        gallery: $('gallery-content'),
        loadMoreBar: $('load-more-anchor'),
        loadMoreStatus: $('load-more-status'),
        btnLoadMore: $('btn-load-more'),
        folderSel: $('sel-folder'),
        sortSel: $('sel-sort'),
        playerSortSel: $('player-sel-sort'),
        groupSel: $('sel-group'),
        searchInp: $('inp-search'),
        searchClear: $('btn-clear-search'),
        kindFilter: $('kind-filter'),
        totalCount: $('total-count'),
        resumePill: $('resume-pill'),
        activeGroupPill: $('active-group-pill'),
        subCountPill: $('sub-count-pill'),
        statsDetail: $('stats-detail'),
        flowPill: $('flow-progress-pill'),
        prewarmPill: $('prewarm-progress-pill'),
        dupsPill: $('dups-progress-pill'),
        modalCacheInfo: $('modal-cache-info'),
        modalDupInfo: $('modal-dup-info'),
        btnPrewarmToggle: $('btn-prewarm-toggle'),
        btnCleanStale: $('btn-clean-stale'),
        btnDupScan: $('btn-dup-scan'),
        btnDupOpen: $('btn-dup-open'),
        rowHideDups: $('row-hide-dups'),
        chkHideDups: $('chk-hide-dups'),
        btnReshuffle: $('btn-reshuffle'),
        btnPlayerReshuffle: $('btn-player-reshuffle'),
        dirLabel: $('current-dir-label'),
        tileSizeInp: $('inp-tile-size'),
        folderModal: $('folder-modal'),
        newPathInp: $('inp-new-path'),
        chkSubfolders: $('chk-subfolders'),
        recentList: $('recent-dirs-list'),
        seriesModal: $('series-modal'),
        seriesTotalBadge: $('series-total-badge'),
        seriesSearchInp: $('inp-series-search'),
        seriesKindFilter: $('series-kind-filter'),
        seriesSortSel: $('sel-series-sort'),
        seriesGrid: $('series-grid'),
        seriesMore: $('series-more'),
        btnSeriesMore: $('btn-series-more'),
        dupsModal: $('dups-modal'),
        dupsSummaryBadge: $('dups-summary-badge'),
        dupsFilter: $('dups-filter'),
        dupsBody: $('dups-body'),
        helpModal: $('help-modal'),
        btnScrollTop: $('btn-scroll-top'),
        paletteModal: $('palette-modal'),
        paletteInp: $('inp-palette'),
        paletteResults: $('palette-results'),
        img1: $('player-img-1'),
        img2: $('player-img-2'),
        vid1: $('player-vid-1'),
        vid2: $('player-vid-2'),
        readerLayer: $('reader-layer'),
        readerBar: $('reader-bar'),
        readerPos: $('reader-pos'),
        btnReaderPrev: $('btn-reader-prev'),
        btnReaderNext: $('btn-reader-next'),
        btnReaderWidth: $('btn-reader-width'),
        infoHud: $('info-hud'),
        btnReaderToggle: $('btn-reader-toggle'),
        btnInfoToggle: $('btn-info-toggle'),
        ambilight: $('ambilight-layer'),
        pCanvas: $('particles-canvas'),
        vizCanvas: $('audio-viz'),
        mediaLayer: $('media-layer'),
        panZoom: $('pan-zoom-wrapper'),
        pauseBadge: $('pause-badge'),
        actionFlash: $('action-flash'),
        nowName: $('now-name'),
        nowIndex: $('now-index'),
        nowSize: $('now-size'),
        nowSeries: $('now-series'),
        nowFolder: $('now-folder'),
        slideProgressFill: $('slide-progress-fill'),
        btnFav: $('btn-favorite'),
        btnResetCam: $('btn-reset-cam'),
        btnTogglePlay: $('btn-toggle-play'),
        filmstrip: $('filmstrip-container'),
        vidControls: $('video-controls'),
        vidProgress: $('vid-progress'),
        vidFill: $('vid-fill'),
        vidTimeCurr: $('vid-time-curr'),
        vidTimeTotal: $('vid-time-total'),
        vidVolInp: $('inp-vid-vol'),
        btnVidMute: $('btn-vid-mute'),
        btnVidSpeed: $('btn-vid-speed'),
        scrubPreview: $('vid-scrub-preview'),
        scrubVideo: $('vid-scrub-video'),
        scrubTime: $('vid-scrub-time'),
        speedInp: $('inp-speed'),
        speedVal: $('val-speed'),
        bgVolInp: $('inp-bg-vol'),
        bgVolVal: $('val-bg-vol'),
        bgAudio: $('bg-audio'),
        fxBtn: $('btn-fx-menu'),
        fxPopover: $('fx-popover'),
        fxAmbilight: $('fx-ambilight'),
        fxParticles: $('fx-particles'),
        fxKenburns: $('fx-kenburns'),
        fxViz: $('fx-viz'),
        fxShuffleNext: $('fx-shuffle-next'),
        fxLoopVid: $('fx-loop-vid'),
        fxFitMode: $('fx-fit-mode'),
        fxAudioDuck: $('fx-audio-duck'),
        fxTransition: $('fx-transition'),
        fxAudioLabel: $('fx-audio-label'),
        btnAudioPrev: $('btn-audio-prev'),
        btnAudioNext: $('btn-audio-next'),
        btnAudioReload: $('btn-audio-reload'),
        fxWheelFlip: $('fx-wheel-flip'),
    };

    const fmtNum = (n) => Number(n || 0).toLocaleString('ru-RU');
    function fmtBytes(bytes) {
        if (!bytes || bytes <= 0) return '0 Б';
        const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
        const i = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
        return (bytes / Math.pow(1024, i)).toFixed(i === 0 ? 0 : i >= 3 ? 2 : 1) + ' ' + units[i];
    }
    function fmtTime(sec) {
        if (!Number.isFinite(sec) || sec < 0) return '0:00';
        const m = Math.floor(sec / 60);
        const s = Math.floor(sec % 60);
        return `${m}:${s < 10 ? '0' : ''}${s}`;
    }
    function fmtMonth(ts) {
        return new Date(ts * 1000).toLocaleString('ru-RU', { month: 'long', year: 'numeric' });
    }
    function mediaUrl(item, endpoint, scopeOverride) {
        const sc = scopeOverride || state.scope;
        return `${endpoint}?scope=${encodeURIComponent(sc)}&rel=${encodeURIComponent(item.rel)}`;
    }
    function relUrl(rel, endpoint, scopeOverride) {
        const sc = scopeOverride || state.scope;
        return `${endpoint}?scope=${encodeURIComponent(sc)}&rel=${encodeURIComponent(rel)}`;
    }
    function showToast(msg, isError = false) {
        while (el.toastContainer.children.length >= 2) {
            el.toastContainer.firstChild.remove();
        }
        const t = document.createElement('div');
        t.className = 'toast' + (isError ? ' error' : '');
        t.textContent = msg;
        el.toastContainer.appendChild(t);
        setTimeout(() => t.remove(), 2600);
    }
    const inPlayer = () => el.playerScreen.classList.contains('active');

    async function fetchJson(url, opts) {
        const res = await fetch(url, opts);
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.msg || `HTTP ${res.status}`);
        return data;
    }

    function decodeCompactPayload(d) {
        if (d.fmt !== 'compact' || !Array.isArray(d.rows)) return d.items || [];
        const exts = d.exts || [];
        const kinds = ['image', 'gif', 'video'];
        const groups = Array.isArray(d.groups) ? d.groups : null;
        const gArr = Array.isArray(d.g) ? d.g : null;
        const rows = d.rows;
        const out = new Array(rows.length);
        for (let i = 0; i < rows.length; i++) {
            const r = rows[i];
            const rel = r[0];
            const slash = rel.lastIndexOf('/');
            const rec = {
                rel,
                folder: slash >= 0 ? rel.slice(0, slash) : '',
                name: slash >= 0 ? rel.slice(slash + 1) : rel,
                ext: exts[r[1]] || '',
                kind: kinds[r[2]] || 'image',
                time: r[3],
                size: r[4],
                fav: r[5] === 1,
            };
            if (groups && gArr && gArr[i]) {
                const gref = gArr[i];
                const gmeta = groups[gref[0] - 1];
                if (gmeta) {
                    rec.gk = gmeta[0];
                    rec.gl = gmeta[1];
                    rec.gt = gmeta[2];
                    rec.gp = gref[1];
                }
            }
            out[i] = rec;
        }
        return out;
    }

    function prefetchThumbBatch(items, priority = false) {
        if (!items || !items.length) return;
        const rels = [];
        for (let i = 0; i < items.length && rels.length < 180; i++) {
            const it = items[i];
            if (it && it.ext !== '.avif') rels.push(it.rel);
        }
        if (!rels.length) return;
        fetch('/api/prefetch_thumbs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ scope: state.scope, rels, priority }),
        }).catch(() => {});
    }

    window.NexusCore = {
        PAGE_SIZE,
        FILMSTRIP_RADIUS,
        DECODED_POOL_MAX,
        MIX_MODES,
        prefs,
        savePrefs,
        saveResume,
        loadResume,
        state,
        el,
        $,
        fmtNum,
        fmtBytes,
        fmtTime,
        fmtMonth,
        mediaUrl,
        relUrl,
        showToast,
        inPlayer,
        fetchJson,
        decodeCompactPayload,
        prefetchThumbBatch,
    };
})();
