const urlInput = document.getElementById('url-input');
const analyzeForm = document.getElementById('analyze-form');
const analyzeBtn = document.getElementById('analyze-btn');
const analyzeBtnText = document.getElementById('analyze-btn-text');
const forceRefreshCheckbox = document.getElementById('force-refresh-checkbox');
const statusBanner = document.getElementById('status-banner');
const emptyState = document.getElementById('empty-state');
const resultsSection = document.getElementById('results-section');
const tabCard = document.getElementById('tab-card');
const tabLineage = document.getElementById('tab-lineage');
const tabCompare = document.getElementById('tab-compare');
const rawJsonPre = document.getElementById('raw-json-pre');
const copyJsonBtn = document.getElementById('copy-json-btn');
const historyList = document.getElementById('history-list');
const refreshHistoryBtn = document.getElementById('refresh-history-btn');
const cachePill = document.getElementById('cache-pill');
const lineageCountPill = document.getElementById('lineage-count-pill');
const compareTabPill = document.getElementById('compare-tab-pill');
const searchDropdown = document.getElementById('search-dropdown');
const searchSpinner = document.getElementById('search-spinner');
const backNavBtn = document.getElementById('back-nav-btn');
const sidebarCompareBtn = document.getElementById('sidebar-compare-btn');
const sidebarCompareCount = document.getElementById('sidebar-compare-count');
const headerCompareBtn = document.getElementById('header-compare-btn');
const headerCompareCount = document.getElementById('header-compare-count');

let currentCard = null;
let navStack = [];
let selectedCompareIds = new Set();
let lastCompareResult = null;
let searchDebounceTimer = null;
let activeSearchController = null;

function esc(value) {
  if (value === null || value === undefined) return '';
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function looksLikeDirectIdentifier(text) {
  const s = text.trim();
  if (!s) return false;
  if (/^https?:\/\//i.test(s)) return true;
  if (/^(doi:|arxiv:)/i.test(s)) return true;
  if (/^10\.\d{4,9}\//i.test(s)) return true;
  return false;
}

function tierBadgeClass(tier) {
  switch (tier) {
    case 'Seminal':
      return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    case 'High-Impact':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'Early Preprint':
      return 'bg-sky-500/15 text-sky-300 border-sky-500/40';
    default:
      return 'bg-indigo-500/15 text-indigo-300 border-indigo-500/40';
  }
}

function supersededBadgeInfo(signal) {
  switch (signal) {
    case 'likely_superseded':
      return {
        label: 'Superseded-By Alert',
        cls: 'bg-rose-500/15 text-rose-300 border-rose-500/40',
        desc: 'High-velocity follow-up or direct replacement papers cite this work.',
      };
    case 'active_followups':
      return {
        label: 'Active Follow-Ups',
        cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40',
        desc: 'Recent citing extensions exist without a clear replacement yet.',
      };
    default:
      return {
        label: 'No Citing Superseders',
        cls: 'bg-slate-800 text-slate-300 border-slate-700',
        desc: 'No incoming citations yet or topic-level fallback used.',
      };
  }
}

function nodeSignalBadge(signal) {
  switch (signal) {
    case 'potential_superseder':
      return '<span class="px-2 py-0.5 text-[10px] font-semibold rounded-full bg-rose-500/20 text-rose-300 border border-rose-500/40">Potential Superseder</span>';
    case 'foundational':
      return '<span class="px-2 py-0.5 text-[10px] font-semibold rounded-full bg-indigo-500/20 text-indigo-300 border border-indigo-500/40">Foundational</span>';
    case 'same_topic':
      return '<span class="px-2 py-0.5 text-[10px] font-semibold rounded-full bg-sky-500/20 text-sky-300 border border-sky-500/40">Same Topic</span>';
    default:
      return '<span class="px-2 py-0.5 text-[10px] font-semibold rounded-full bg-emerald-500/20 text-emerald-300 border border-emerald-500/40">Extension</span>';
  }
}

function showBanner(message, type = 'info') {
  statusBanner.classList.remove(
    'hidden',
    'bg-rose-950/60',
    'border-rose-700/60',
    'text-rose-200',
    'bg-indigo-950/60',
    'border-indigo-700/60',
    'text-indigo-200'
  );
  statusBanner.classList.add('border');
  if (type === 'error') {
    statusBanner.classList.add('bg-rose-950/60', 'border-rose-700/60', 'text-rose-200');
  } else {
    statusBanner.classList.add('bg-indigo-950/60', 'border-indigo-700/60', 'text-indigo-200');
  }
  statusBanner.textContent = message;
}

function hideBanner() {
  statusBanner.classList.add('hidden');
}

function setLoading(loading, label = 'Resolving...') {
  analyzeBtn.disabled = loading;
  if (loading) {
    analyzeBtnText.innerHTML = `<span class="inline-flex items-center gap-2"><span class="spinner"></span>${esc(label)}</span>`;
  } else {
    analyzeBtnText.textContent = 'Analyze';
  }
}

function updateBackButton() {
  if (navStack.length > 0) {
    const prev = navStack[navStack.length - 1];
    backNavBtn.textContent = `← Back: ${prev.title.slice(0, 28)}${prev.title.length > 28 ? '…' : ''}`;
    backNavBtn.classList.remove('hidden');
  } else {
    backNavBtn.classList.add('hidden');
  }
}

function updateCompareUI() {
  const count = selectedCompareIds.size;
  sidebarCompareCount.textContent = String(count);
  headerCompareCount.textContent = String(count);
  compareTabPill.textContent = String(count);
  sidebarCompareBtn.disabled = count < 2;
  headerCompareBtn.classList.toggle('hidden', count < 2);
}

function switchTab(tabName) {
  document.querySelectorAll('.tab-btn').forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle('active', active);
    btn.classList.toggle('border-indigo-500', active);
    btn.classList.toggle('text-white', active);
    btn.classList.toggle('border-transparent', !active);
    btn.classList.toggle('text-slate-400', !active);
  });
  document.querySelectorAll('.tab-panel').forEach((panel) => {
    panel.classList.toggle('hidden', panel.id !== `tab-${tabName}`);
  });
  if (tabName === 'lineage') {
    requestAnimationFrame(drawLineageConnectors);
  }
  if (tabName === 'compare') {
    renderComparePlaceholderOrResult();
  }
}

function buildBibtex(card) {
  const m = card.metadata;
  const firstAuthor = (m.authors?.[0] || 'unknown').split(/\s+/).pop().toLowerCase().replace(/[^a-z0-9]/g, '') || 'paper';
  const year = m.year || 'nd';
  const firstWord = (m.title || 'work').toLowerCase().replace(/[^a-z0-9\s]/g, '').trim().split(/\s+/)[0] || 'work';
  const key = `${firstAuthor}${year}${firstWord}`;
  const isArxiv = Boolean(m.arxiv_id) && (!m.venue || /arxiv/i.test(m.venue));
  const entryType = isArxiv ? 'misc' : /conference|proceedings|neurips|iclr|icml|cvpr|acl/i.test(m.venue || '') ? 'inproceedings' : 'article';
  const lines = [`@${entryType}{${key},`];
  lines.push(`  title = {${m.title}},`);
  if (m.authors?.length) lines.push(`  author = {${m.authors.join(' and ')}},`);
  if (m.year) lines.push(`  year = {${m.year}},`);
  if (entryType === 'inproceedings' && m.venue) lines.push(`  booktitle = {${m.venue}},`);
  else if (entryType === 'article' && m.venue) lines.push(`  journal = {${m.venue}},`);
  if (m.doi) lines.push(`  doi = {${m.doi}},`);
  if (m.arxiv_id) {
    lines.push(`  eprint = {${m.arxiv_id}},`);
    lines.push(`  archivePrefix = {arXiv},`);
  }
  lines.push(`  url = {${card.canonical_url}}`);
  lines.push('}');
  return lines.join('\n');
}

function buildMarkdownBrief(card) {
  const m = card.metadata;
  const im = card.impact_metrics;
  const ai = card.ai_analysis;
  const deep = card.deep_analysis;
  const parts = [
    `# ${m.title}`,
    `**ID:** \`${card.paper_id}\` | **Venue:** ${m.venue || 'Unknown'} (${m.year || '?'}) | **Citations:** ${im.citation_count.toLocaleString()} (${im.citations_per_year}/yr, Tier: ${im.impact_tier})`,
    `**Authors:** ${m.authors?.join(', ') || 'Unavailable'}`,
    `**URL:** ${card.canonical_url}${m.open_access_pdf ? ` | **PDF:** ${m.open_access_pdf}` : ''}`,
    '',
  ];
  if (ai) {
    parts.push(`## Summary (${ai.primary_field})`);
    parts.push(ai.one_line_summary, '');
    parts.push(`**Problem Solved:** ${ai.problem_solved}`, '');
    parts.push('**Methodology:**', ...ai.methodology.map((x) => `- ${x}`), '');
    parts.push('**Key Findings:**', ...ai.key_findings.map((x) => `- ${x}`), '');
    parts.push(`**Delta vs. Prior Art:** ${ai.delta_vs_prior_art}`, '');
  }
  if (deep) {
    parts.push(`## Full-Text Deep Extraction (${deep.extracted_pages} pages)`);
    parts.push('**Datasets & Benchmarks:**', ...deep.datasets_and_benchmarks.map((x) => `- ${x}`), '');
    parts.push('**Quantitative Results:**', ...deep.quantitative_results.map((x) => `- ${x}`), '');
    parts.push('**Limitations & Caveats:**', ...deep.limitations_and_caveats.map((x) => `- ${x}`), '');
  }
  if (card.lineage.ancestors.length || card.lineage.descendants.length) {
    parts.push(`## Citation Lineage (${card.lineage.superseded_signal})`);
    if (card.lineage.ancestors.length) {
      parts.push('**Built On:**', ...card.lineage.ancestors.map((a) => `- [${a.year || '?'}] ${a.title} (${a.citation_count.toLocaleString()} cit)`));
    }
    if (card.lineage.descendants.length) {
      parts.push('**Follow-ups / Superseders:**', ...card.lineage.descendants.map((d) => `- [${d.year || '?'}] ${d.title} [${d.signal}] (${d.citations_per_year}/yr)`));
    }
  }
  return parts.join('\n');
}

function renderCitationVelocityChart(metrics) {
  const raw = [...(metrics.counts_by_year || [])].sort((a, b) => a.year - b.year);
  if (!raw.length) {
    return `
      <div class="bg-[#070b14]/80 border border-slate-800/80 rounded-xl p-4 flex items-center justify-between text-xs text-slate-500">
        <span>Citation Velocity Trajectory</span>
        <span>No yearly citation breakdown indexed yet</span>
      </div>
    `;
  }

  const recent = raw.slice(-10);
  const maxVal = Math.max(1, ...recent.map((r) => r.cited_by_count));
  const peak = recent.reduce((a, b) => (b.cited_by_count > a.cited_by_count ? b : a), recent[0]);

  let trendLabel = 'Steady';
  let trendCls = 'bg-slate-800 text-slate-300 border-slate-700';
  if (recent.length >= 3) {
    const lastFull = recent[recent.length - 2].cited_by_count;
    const prev = recent[recent.length - 3].cited_by_count;
    if (lastFull > prev * 1.15) {
      trendLabel = 'Accelerating ↑';
      trendCls = 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    } else if (lastFull < prev * 0.75) {
      trendLabel = 'Cooling ↓';
      trendCls = 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    }
  }

  const width = 560;
  const height = 132;
  const padX = 16;
  const padTop = 22;
  const padBottom = 24;
  const chartW = width - padX * 2;
  const chartH = height - padTop - padBottom;
  const step = chartW / recent.length;
  const barW = Math.min(34, Math.max(12, step * 0.58));

  const points = [];
  const barsSvg = recent
    .map((item, idx) => {
      const h = Math.max(3, (item.cited_by_count / maxVal) * chartH);
      const x = padX + idx * step + (step - barW) / 2;
      const y = padTop + (chartH - h);
      const cx = x + barW / 2;
      points.push(`${cx.toFixed(1)},${y.toFixed(1)}`);
      const isPeak = item.year === peak.year;
      return `
        <g class="chart-bar-group">
          <title>${item.year}: ${item.cited_by_count.toLocaleString()} citations</title>
          <rect class="chart-bar" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="4"
                fill="${isPeak ? '#818cf8' : '#334155'}" />
          <text class="chart-label" x="${cx.toFixed(1)}" y="${(y - 5).toFixed(1)}" text-anchor="middle"
                fill="#cbd5e1" font-size="9" opacity="${isPeak ? '1' : '0'}">${item.cited_by_count.toLocaleString()}</text>
          <text x="${cx.toFixed(1)}" y="${height - 6}" text-anchor="middle" fill="#64748b" font-size="10">${item.year}</text>
        </g>
      `;
    })
    .join('');

  const lineSvg =
    points.length >= 2
      ? `<polyline fill="none" stroke="#22d3ee" stroke-width="1.75" stroke-opacity="0.7" points="${points.join(' ')}" />`
      : '';

  return `
    <div class="bg-[#070b14]/80 border border-slate-800/80 rounded-xl p-4 space-y-2">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <span class="text-xs font-semibold uppercase tracking-wider text-slate-300">Citation Velocity by Year</span>
          <span class="text-[10px] px-2 py-0.5 rounded-full border ${trendCls}">${trendLabel}</span>
        </div>
        <span class="text-xs text-slate-400 font-mono">Peak: ${peak.year} (${peak.cited_by_count.toLocaleString()} cit)</span>
      </div>
      <svg viewBox="0 0 ${width} ${height}" class="w-full h-32 overflow-visible">
        <line x1="${padX}" y1="${padTop + chartH}" x2="${width - padX}" y2="${padTop + chartH}" stroke="#1e293b" stroke-width="1" />
        ${barsSvg}
        ${lineSvg}
      </svg>
    </div>
  `;
}

function renderDeepAnalysisSection(card) {
  const deep = card.deep_analysis;
  const hasPdf = Boolean(card.metadata.open_access_pdf);

  if (!deep) {
    return `
      <div class="bg-gradient-to-r from-slate-900 to-indigo-950/30 border border-slate-800 rounded-2xl p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div class="space-y-1">
          <div class="flex items-center gap-2">
            <h3 class="text-sm font-semibold text-white">Full-Text Open-Access PDF Deep Extraction</h3>
            <span class="text-[10px] font-mono px-2 py-0.5 rounded bg-indigo-500/15 text-indigo-300 border border-indigo-500/30">PyMuPDF + Gemini</span>
          </div>
          <p class="text-xs text-slate-400">
            ${
              hasPdf
                ? 'Go beyond the abstract: extract datasets, hyperparameters, quantitative benchmark results, and limitations directly from the PDF.'
                : 'No open-access PDF link is indexed for this paper.'
            }
          </p>
        </div>
        ${
          hasPdf
            ? `<button id="deep-analyze-btn" type="button" class="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white transition shrink-0 shadow-md shadow-emerald-950/40">
                 Deep Analyze PDF →
               </button>`
            : ''
        }
      </div>
    `;
  }

  return `
    <div class="bg-[#0b1322] border border-emerald-500/35 rounded-2xl p-5 space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <span class="px-2.5 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 text-xs font-semibold">Full-Text Verified</span>
          <span class="text-xs text-slate-400 font-mono">${deep.extracted_pages} pages • ${deep.extracted_chars.toLocaleString()} chars • ${esc(deep.model_used)}</span>
        </div>
        <button id="deep-analyze-btn" type="button" data-force="true" class="text-xs px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700">
          Re-extract PDF
        </button>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div class="bg-[#070b14]/80 border border-slate-800 rounded-xl p-4">
          <h4 class="text-xs font-semibold uppercase tracking-wider text-cyan-300 mb-2">Datasets & Benchmarks</h4>
          <ul class="space-y-1.5 text-xs text-slate-200 list-disc pl-4">
            ${deep.datasets_and_benchmarks.map((x) => `<li>${esc(x)}</li>`).join('')}
          </ul>
        </div>

        <div class="bg-[#070b14]/80 border border-slate-800 rounded-xl p-4">
          <h4 class="text-xs font-semibold uppercase tracking-wider text-indigo-300 mb-2">Hyperparameters & Setup</h4>
          <ul class="space-y-1.5 text-xs text-slate-200 list-disc pl-4">
            ${deep.hyperparameters_and_setup.map((x) => `<li>${esc(x)}</li>`).join('')}
          </ul>
        </div>

        <div class="bg-[#070b14]/80 border border-slate-800 rounded-xl p-4">
          <h4 class="text-xs font-semibold uppercase tracking-wider text-emerald-300 mb-2">Quantitative Results</h4>
          <ul class="space-y-1.5 text-xs text-slate-200 list-disc pl-4">
            ${deep.quantitative_results.map((x) => `<li>${esc(x)}</li>`).join('')}
          </ul>
        </div>

        <div class="bg-[#070b14]/80 border border-rose-500/20 rounded-xl p-4">
          <h4 class="text-xs font-semibold uppercase tracking-wider text-rose-300 mb-2">Limitations & Caveats</h4>
          <ul class="space-y-1.5 text-xs text-slate-200 list-disc pl-4">
            ${deep.limitations_and_caveats.map((x) => `<li>${esc(x)}</li>`).join('')}
          </ul>
        </div>
      </div>

      <div class="text-xs text-slate-300 bg-[#070b14]/60 border border-slate-800/80 rounded-xl p-3">
        <strong class="text-slate-200">Reproducibility:</strong> ${esc(deep.reproducibility_notes)}
      </div>
    </div>
  `;
}

function renderCard(card) {
  currentCard = card;
  emptyState.classList.add('hidden');
  resultsSection.classList.remove('hidden');

  const meta = card.metadata;
  const metrics = card.impact_metrics;
  const lineage = card.lineage;
  const ai = card.ai_analysis;
  const radarInfo = supersededBadgeInfo(lineage.superseded_signal);
  const topSuperseder = lineage.descendants.find((d) => d.signal === 'potential_superseder');
  const inCompare = selectedCompareIds.has(card.paper_id);

  cachePill.textContent = card.cached ? 'Cached Hit' : 'Live Resolved';
  cachePill.className = card.cached
    ? 'text-xs px-2.5 py-1 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 mb-1'
    : 'text-xs px-2.5 py-1 rounded-full bg-indigo-500/15 text-indigo-300 border border-indigo-500/40 mb-1';

  lineageCountPill.textContent = String((lineage.ancestors?.length || 0) + (lineage.descendants?.length || 0));

  const authorsText = meta.authors?.length
    ? meta.authors.slice(0, 8).join(', ') + (meta.authors.length > 8 ? ` +${meta.authors.length - 8} more` : '')
    : 'Authors unavailable';

  const supersededBanner =
    lineage.superseded_signal === 'likely_superseded' && topSuperseder
      ? `<div class="rounded-xl border border-rose-500/40 bg-rose-950/35 px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
           <div class="text-xs text-rose-200">
             <strong class="text-rose-300">Superseded-By Radar:</strong>
             Follow-up work <span class="font-semibold text-white">${esc(topSuperseder.title)}</span> (${esc(topSuperseder.year || '?')}, ${topSuperseder.citations_per_year}/yr) shows strong replacement/improvement momentum.
           </div>
           <button type="button" class="pivot-superseder-btn shrink-0 text-xs px-3 py-1.5 rounded-lg bg-rose-500/20 hover:bg-rose-500/35 text-rose-200 border border-rose-500/40 font-semibold" data-url="${esc(topSuperseder.url)}">
             Inspect Follow-up →
           </button>
         </div>`
      : '';

  const partialWarning =
    card.analysis_status === 'partial_no_llm'
      ? `<div class="rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-xs text-amber-200">
           <strong>LLM Analysis Unavailable:</strong> Showing verified academic-graph metadata and citation lineage only.
         </div>`
      : ai && !ai.abstract_available
      ? `<div class="rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-xs text-amber-200">
           <strong>Title-Only Mode:</strong> Publisher did not expose an abstract via OpenAlex/Crossref/S2; AI synthesis is grounded strictly in title, venue, and citation lineage.
         </div>`
      : '';

  const aiHtml = ai
    ? `
      <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div class="bg-[#0d1424] border border-slate-800 rounded-2xl p-5 space-y-3 md:col-span-2">
          <div class="flex flex-wrap items-center gap-2">
            <button type="button" class="topic-pill px-2.5 py-1 rounded-lg bg-indigo-500/15 hover:bg-indigo-500/25 text-indigo-300 border border-indigo-500/30 text-xs font-semibold" data-query="${esc(ai.primary_field)}">${esc(ai.primary_field)}</button>
            ${ai.subfields
              .map(
                (s) =>
                  `<button type="button" class="topic-pill px-2 py-0.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs border border-slate-700/70" data-query="${esc(s)}">${esc(s)}</button>`
              )
              .join('')}
          </div>
          <div>
            <h3 class="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-1">TL;DR Summary</h3>
            <p class="text-sm text-slate-100 leading-relaxed">${esc(ai.one_line_summary)}</p>
          </div>
          <div class="pt-2 border-t border-slate-800/80">
            <h3 class="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-1">Problem Solved</h3>
            <p class="text-sm text-slate-300 leading-relaxed">${esc(ai.problem_solved)}</p>
          </div>
        </div>

        <div class="bg-[#0d1424] border border-slate-800 rounded-2xl p-5">
          <h3 class="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-3">Methodology</h3>
          <ul class="space-y-2 text-sm text-slate-200 list-disc pl-4">
            ${ai.methodology.map((m) => `<li>${esc(m)}</li>`).join('')}
          </ul>
        </div>

        <div class="bg-[#0d1424] border border-slate-800 rounded-2xl p-5">
          <h3 class="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-3">Key Findings</h3>
          <ul class="space-y-2 text-sm text-slate-200 list-disc pl-4">
            ${ai.key_findings.map((f) => `<li>${esc(f)}</li>`).join('')}
          </ul>
        </div>

        <div class="bg-indigo-950/25 border border-indigo-500/30 rounded-2xl p-5 md:col-span-2 space-y-2">
          <h3 class="text-xs font-semibold uppercase tracking-wider text-indigo-300">Delta vs. Prior Art (Lineage Grounded)</h3>
          <p class="text-sm text-slate-200 leading-relaxed">${esc(ai.delta_vs_prior_art)}</p>
        </div>

        <div class="bg-[#0d1424] border border-slate-800 rounded-2xl p-5 md:col-span-2 space-y-1.5">
          <div class="flex items-center justify-between">
            <h3 class="text-xs font-semibold uppercase tracking-wider text-slate-400">Grounded Impact Rationale</h3>
            <span class="text-[11px] text-slate-500 font-mono">Model: ${esc(ai.model_used)}</span>
          </div>
          <p class="text-sm text-slate-300 leading-relaxed">${esc(ai.impact_rationale)}</p>
        </div>
      </div>
    `
    : '';

  tabCard.innerHTML = `
    ${supersededBanner}
    ${partialWarning}

    <!-- Verified Header & Toolbar -->
    <div class="bg-[#0d1424] border border-slate-800 rounded-2xl p-5 sm:p-6 space-y-4 shadow-xl">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2 text-xs">
          <span class="font-mono px-2 py-0.5 rounded-md bg-slate-800 text-slate-300 border border-slate-700">${esc(card.paper_id)}</span>
          <span class="px-2 py-0.5 rounded-md bg-slate-800/80 text-slate-400">Source: ${esc(meta.source_provider)}</span>
          <span class="px-2.5 py-0.5 rounded-full border font-semibold ${tierBadgeClass(metrics.impact_tier)}">${esc(metrics.impact_tier)}</span>
          <span class="px-2.5 py-0.5 rounded-full border font-semibold ${radarInfo.cls}">${esc(radarInfo.label)}</span>
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          <button id="toggle-compare-card-btn" type="button" class="text-xs px-2.5 py-1.5 rounded-lg border font-medium transition ${inCompare ? 'bg-cyan-500/20 text-cyan-200 border-cyan-500/50' : 'bg-slate-800 hover:bg-slate-700 text-slate-200 border-slate-700'}">
            ${inCompare ? '✓ In Compare' : '+ Compare'}
          </button>
          <button id="copy-bibtex-btn" type="button" class="text-xs px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700">
            Copy BibTeX
          </button>
          <button id="download-bib-btn" type="button" class="text-xs px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700">
            .bib
          </button>
          <button id="copy-md-btn" type="button" class="text-xs px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700">
            Copy MD
          </button>
          ${
            meta.open_access_pdf
              ? `<a href="${esc(meta.open_access_pdf)}" target="_blank" rel="noopener noreferrer" class="text-xs px-2.5 py-1.5 rounded-lg bg-emerald-600/20 hover:bg-emerald-600/30 text-emerald-300 border border-emerald-500/40 font-medium">PDF ↗</a>`
              : ''
          }
          <a href="${esc(card.canonical_url)}" target="_blank" rel="noopener noreferrer" class="text-xs px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700">Source ↗</a>
        </div>
      </div>

      <div>
        <h2 class="text-xl sm:text-2xl font-bold text-white leading-snug">${esc(meta.title)}</h2>
        <p class="mt-2 text-sm text-slate-300">${esc(authorsText)}</p>
        ${
          meta.affiliations?.length
            ? `<p class="mt-1 text-xs text-slate-400">${esc(meta.affiliations.slice(0, 4).join(' • '))}</p>`
            : ''
        }
      </div>

      <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 pt-3 border-t border-slate-800">
        <div class="bg-[#070b14]/80 border border-slate-800/80 rounded-xl p-3">
          <div class="text-[11px] text-slate-400">Venue / Year</div>
          <div class="text-sm font-semibold text-white truncate" title="${esc(meta.venue || 'Unknown')}">${esc(meta.venue || 'Unknown')}</div>
          <div class="text-xs text-slate-400">${esc(meta.year || 'N/A')}</div>
        </div>
        <div class="bg-[#070b14]/80 border border-slate-800/80 rounded-xl p-3">
          <div class="text-[11px] text-slate-400">Real Citations</div>
          <div class="text-lg font-bold font-mono text-white">${metrics.citation_count.toLocaleString()}</div>
        </div>
        <div class="bg-[#070b14]/80 border border-slate-800/80 rounded-xl p-3">
          <div class="text-[11px] text-slate-400">Velocity</div>
          <div class="text-lg font-bold font-mono text-indigo-300">${metrics.citations_per_year}<span class="text-xs font-normal text-slate-400">/yr</span></div>
        </div>
        <div class="bg-[#070b14]/80 border border-slate-800/80 rounded-xl p-3">
          <div class="text-[11px] text-slate-400">FWCI (Field-Norm)</div>
          <div class="text-lg font-bold font-mono text-white">${metrics.fwci !== null ? metrics.fwci : '—'}</div>
        </div>
        <div class="bg-[#070b14]/80 border border-slate-800/80 rounded-xl p-3">
          <div class="text-[11px] text-slate-400">Impact Score</div>
          <div class="text-lg font-bold font-mono text-emerald-300">${metrics.computed_impact_score}<span class="text-xs font-normal text-slate-400">/100</span></div>
        </div>
      </div>

      ${renderCitationVelocityChart(metrics)}
    </div>

    ${renderDeepAnalysisSection(card)}
    ${aiHtml}

    ${
      meta.abstract
        ? `<details class="bg-[#0d1424]/70 border border-slate-800 rounded-2xl p-4">
             <summary class="text-xs font-semibold uppercase tracking-wider text-slate-400 cursor-pointer hover:text-slate-200">Verified Abstract (${esc(meta.source_provider)})</summary>
             <p class="mt-3 text-sm text-slate-300 leading-relaxed">${esc(meta.abstract)}</p>
           </details>`
        : ''
    }
  `;

  bindCardEvents(card);
  renderLineage(card);
  rawJsonPre.textContent = JSON.stringify(card, null, 2);
}

function bindCardEvents(card) {
  const pivotBtn = tabCard.querySelector('.pivot-superseder-btn');
  if (pivotBtn) {
    pivotBtn.addEventListener('click', () => pivotToPaper(pivotBtn.dataset.url));
  }

  tabCard.querySelectorAll('.topic-pill').forEach((btn) => {
    btn.addEventListener('click', () => {
      urlInput.value = btn.dataset.query;
      urlInput.focus();
      triggerTitleSearch(btn.dataset.query);
    });
  });

  const copyBibBtn = document.getElementById('copy-bibtex-btn');
  copyBibBtn.addEventListener('click', async () => {
    await navigator.clipboard.writeText(buildBibtex(card));
    copyBibBtn.textContent = 'Copied!';
    setTimeout(() => (copyBibBtn.textContent = 'Copy BibTeX'), 1500);
  });

  document.getElementById('download-bib-btn').addEventListener('click', () => {
    const blob = new Blob([buildBibtex(card)], { type: 'application/x-bibtex' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${card.paper_id.replace(/[^a-z0-9._-]/gi, '_')}.bib`;
    a.click();
    URL.revokeObjectURL(a.href);
  });

  const copyMdBtn = document.getElementById('copy-md-btn');
  copyMdBtn.addEventListener('click', async () => {
    await navigator.clipboard.writeText(buildMarkdownBrief(card));
    copyMdBtn.textContent = 'Copied!';
    setTimeout(() => (copyMdBtn.textContent = 'Copy MD'), 1500);
  });

  document.getElementById('toggle-compare-card-btn').addEventListener('click', () => {
    toggleCompareSelection(card.paper_id);
    renderCard(card);
    loadHistory();
  });

  const deepBtn = document.getElementById('deep-analyze-btn');
  if (deepBtn) {
    deepBtn.addEventListener('click', () => runDeepPdf(card.paper_id, deepBtn.dataset.force === 'true'));
  }
}

function renderNodeCard(node, side) {
  const isSuperseder = node.signal === 'potential_superseder';
  const borderCls = isSuperseder
    ? 'border-rose-500/45 bg-rose-950/15'
    : side === 'ancestor'
    ? 'border-indigo-500/30 bg-[#070b14]/90'
    : 'border-emerald-500/30 bg-[#070b14]/90';

  return `
    <div class="lineage-node-${side} border ${borderCls} rounded-xl p-3.5 space-y-2 hover:border-slate-500 transition shadow-md" data-node-id="${esc(node.paper_id)}">
      <div class="flex flex-wrap items-center justify-between gap-1.5">
        ${nodeSignalBadge(node.signal)}
        <span class="text-[11px] font-mono text-slate-400">${esc(node.year || '?')} • ${node.citation_count.toLocaleString()} cit</span>
      </div>
      <h4 class="text-xs font-semibold text-white leading-snug line-clamp-2">${esc(node.title)}</h4>
      <p class="text-[11px] text-slate-400 truncate">${esc(node.venue || 'Unknown venue')}</p>
      <p class="text-[11px] text-slate-300">${esc(node.reason)}</p>
      <div class="pt-1 flex items-center justify-between gap-2">
        <a href="${esc(node.url)}" target="_blank" rel="noopener noreferrer" class="text-[11px] text-slate-500 hover:text-slate-300">External ↗</a>
        <button type="button" class="inspect-node-btn text-[11px] px-2.5 py-1 rounded-lg bg-indigo-600/20 hover:bg-indigo-600/40 text-indigo-300 border border-indigo-500/40 font-medium" data-url="${esc(node.url)}">
          Analyze Node →
        </button>
      </div>
    </div>
  `;
}

function renderLineage(card) {
  const lineage = card.lineage;
  const radarInfo = supersededBadgeInfo(lineage.superseded_signal);
  const modeNote =
    lineage.fallback_mode === 'same_topic_recent'
      ? 'Cold-start mode: 0 citations so far — showing recent high-momentum works in the same OpenAlex topic.'
      : lineage.fallback_mode === 'unavailable'
      ? 'OpenAlex citation graph unavailable for this work.'
      : `${lineage.total_referenced_works} outgoing refs • ${lineage.total_citing_works.toLocaleString()} incoming citations`;

  tabLineage.innerHTML = `
    <div class="border rounded-2xl p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 ${radarInfo.cls}">
      <div>
        <div class="text-sm font-semibold">${esc(radarInfo.label)}</div>
        <div class="text-xs opacity-90 mt-0.5">${esc(radarInfo.desc)}</div>
      </div>
      <div class="text-xs font-mono opacity-85">${esc(modeNote)}</div>
    </div>

    <div id="lineage-stage" class="lineage-stage relative bg-[#0d1424] border border-slate-800 rounded-2xl p-5 overflow-hidden">
      <svg id="lineage-svg" class="lineage-svg hidden xl:block absolute inset-0 w-full h-full pointer-events-none z-0" preserveAspectRatio="none"></svg>

      <div class="lineage-grid relative z-10 grid grid-cols-1 xl:grid-cols-11 gap-5 items-center">
        <!-- Left: Ancestors -->
        <div class="xl:col-span-4 space-y-3">
          <div class="flex items-center justify-between px-1">
            <h3 class="text-xs font-semibold uppercase tracking-wider text-indigo-300">Built On (Ancestors)</h3>
            <span class="text-[11px] text-slate-500">${lineage.ancestors.length}</span>
          </div>
          ${
            lineage.ancestors.length
              ? `<div class="space-y-3">${lineage.ancestors.map((n) => renderNodeCard(n, 'ancestor')).join('')}</div>`
              : `<div class="border border-dashed border-slate-800 rounded-xl p-5 text-xs text-slate-500 text-center">No referenced works indexed in OpenAlex.</div>`
          }
        </div>

        <!-- Center: Focal Paper Hub -->
        <div class="xl:col-span-3 flex flex-col items-center justify-center">
          <div id="lineage-center-node" class="w-full bg-gradient-to-b from-indigo-950/60 to-[#070b14] border-2 border-indigo-500/60 rounded-2xl p-4 shadow-xl shadow-indigo-950/40 space-y-2">
            <div class="flex items-center justify-between text-[11px]">
              <span class="px-2 py-0.5 rounded-full bg-indigo-500/20 text-indigo-200 border border-indigo-400/40 font-semibold">Focal Paper</span>
              <span class="font-mono text-slate-400">${esc(card.metadata.year || '?')}</span>
            </div>
            <h3 class="text-sm font-bold text-white leading-snug">${esc(card.metadata.title)}</h3>
            <p class="text-[11px] text-slate-400">${esc(card.metadata.venue || 'Unknown')}</p>
            <div class="pt-2 border-t border-slate-800 flex items-center justify-between text-xs font-mono">
              <span class="text-slate-300">${card.impact_metrics.citation_count.toLocaleString()} cit</span>
              <span class="text-indigo-300">${card.impact_metrics.citations_per_year}/yr</span>
              <span class="text-emerald-300">${card.impact_metrics.computed_impact_score}/100</span>
            </div>
          </div>
        </div>

        <!-- Right: Descendants / Superseders -->
        <div class="xl:col-span-4 space-y-3">
          <div class="flex items-center justify-between px-1">
            <h3 class="text-xs font-semibold uppercase tracking-wider text-emerald-300">
              ${lineage.fallback_mode === 'same_topic_recent' ? 'Same-Topic Momentum' : 'Extended / Superseded By'}
            </h3>
            <span class="text-[11px] text-slate-500">${lineage.descendants.length}</span>
          </div>
          ${
            lineage.descendants.length
              ? `<div class="space-y-3">${lineage.descendants.map((n) => renderNodeCard(n, 'descendant')).join('')}</div>`
              : `<div class="border border-dashed border-slate-800 rounded-xl p-5 text-xs text-slate-500 text-center">No citing follow-ups or topic works found.</div>`
          }
        </div>
      </div>
    </div>
  `;

  tabLineage.querySelectorAll('.inspect-node-btn').forEach((btn) => {
    btn.addEventListener('click', () => pivotToPaper(btn.dataset.url));
  });

  const stageEl = document.getElementById('lineage-stage');
  if (stageEl && typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(() => drawLineageConnectors());
    ro.observe(stageEl);
  }
  requestAnimationFrame(drawLineageConnectors);
}

function drawLineageConnectors() {
  const stage = document.getElementById('lineage-stage');
  const svg = document.getElementById('lineage-svg');
  const center = document.getElementById('lineage-center-node');
  if (!stage || !svg || !center || window.innerWidth < 1280) {
    if (svg) svg.innerHTML = '';
    return;
  }

  const stageRect = stage.getBoundingClientRect();
  const centerRect = center.getBoundingClientRect();
  if (stageRect.width === 0 || centerRect.width === 0) return;

  const cLeftX = centerRect.left - stageRect.left;
  const cRightX = centerRect.right - stageRect.left;
  const cMidY = centerRect.top - stageRect.top + centerRect.height / 2;

  const paths = [];
  stage.querySelectorAll('.lineage-node-ancestor').forEach((el) => {
    const r = el.getBoundingClientRect();
    const x1 = r.right - stageRect.left;
    const y1 = r.top - stageRect.top + r.height / 2;
    const dx = (cLeftX - x1) * 0.55;
    paths.push(
      `<path d="M ${x1} ${y1} C ${x1 + dx} ${y1}, ${cLeftX - dx} ${cMidY}, ${cLeftX} ${cMidY}" fill="none" stroke="rgba(129, 140, 248, 0.45)" stroke-width="2" />`
    );
  });

  stage.querySelectorAll('.lineage-node-descendant').forEach((el) => {
    const r = el.getBoundingClientRect();
    const x2 = r.left - stageRect.left;
    const y2 = r.top - stageRect.top + r.height / 2;
    const dx = (x2 - cRightX) * 0.55;
    const isSup = el.className.includes('border-rose-500');
    const color = isSup ? 'rgba(244, 63, 94, 0.65)' : 'rgba(52, 211, 153, 0.45)';
    paths.push(
      `<path d="M ${cRightX} ${cMidY} C ${cRightX + dx} ${cMidY}, ${x2 - dx} ${y2}, ${x2} ${y2}" fill="none" stroke="${color}" stroke-width="${isSup ? 2.5 : 2}" />`
    );
  });

  svg.setAttribute('viewBox', `0 0 ${stageRect.width} ${stageRect.height}`);
  svg.innerHTML = paths.join('');
}

window.addEventListener('resize', () => {
  if (!tabLineage.classList.contains('hidden')) {
    drawLineageConnectors();
  }
});

function renderComparePlaceholderOrResult() {
  if (lastCompareResult && selectedCompareIds.size >= 2) {
    renderCompareMatrix(lastCompareResult);
    return;
  }

  tabCompare.innerHTML = `
    <div class="bg-[#0d1424] border border-slate-800 rounded-2xl p-8 text-center space-y-3">
      <h3 class="text-base font-semibold text-white">Side-by-Side Literature Comparison Matrix</h3>
      <p class="text-xs text-slate-400 max-w-lg mx-auto">
        Check 2 to 4 papers in the <strong>Paper Library</strong> sidebar (or click <strong>+ Compare</strong> on any paper card), then click <strong>Compare Selected</strong> to generate a structured comparison matrix and Gemini tradeoff synthesis.
      </p>
      <div class="text-xs font-mono text-cyan-300">Currently selected: ${selectedCompareIds.size}/4</div>
      ${
        selectedCompareIds.size >= 2
          ? `<button id="run-compare-inline-btn" type="button" class="px-4 py-2 rounded-xl bg-cyan-600 hover:bg-cyan-500 text-xs font-semibold text-white">Run Comparison Now</button>`
          : ''
      }
    </div>
  `;

  const inlineBtn = document.getElementById('run-compare-inline-btn');
  if (inlineBtn) inlineBtn.addEventListener('click', runCompare);
}

function renderCompareMatrix(data) {
  const papers = data.papers;
  const syn = data.synthesis;

  const colHeaders = papers
    .map(
      (p) => `
      <th class="p-3.5 text-left align-top min-w-[220px] border-b border-slate-800 bg-[#070b14]/70">
        <div class="text-xs font-semibold text-white leading-snug line-clamp-2">${esc(p.metadata.title)}</div>
        <div class="mt-1 text-[11px] text-slate-400 font-normal">${esc(p.metadata.venue || 'Unknown')} (${esc(p.metadata.year || '?')})</div>
      </th>`
    )
    .join('');

  const buildRow = (label, fn) => `
    <tr class="border-b border-slate-800/70 hover:bg-slate-900/40">
      <td class="p-3.5 text-xs font-semibold text-slate-300 align-top w-40 bg-[#0b1120]/60">${esc(label)}</td>
      ${papers.map((p) => `<td class="p-3.5 text-xs text-slate-200 align-top leading-relaxed">${fn(p)}</td>`).join('')}
    </tr>
  `;

  const synthesisHtml = syn
    ? `
      <div class="bg-[#0b1322] border border-cyan-500/35 rounded-2xl p-5 space-y-4">
        <div class="flex items-center justify-between">
          <h3 class="text-sm font-semibold text-cyan-300">Gemini Multi-Paper Tradeoff Synthesis</h3>
          <span class="text-[11px] font-mono text-slate-400">${esc(data.synthesis_model || '')}</span>
        </div>
        <p class="text-sm text-slate-100 leading-relaxed">${esc(syn.executive_verdict)}</p>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div class="bg-[#070b14]/80 border border-slate-800 rounded-xl p-4">
            <h4 class="text-xs font-semibold uppercase tracking-wider text-emerald-300 mb-2">Shared Ground</h4>
            <ul class="space-y-1.5 text-xs text-slate-200 list-disc pl-4">${syn.shared_ground.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
          </div>
          <div class="bg-[#070b14]/80 border border-slate-800 rounded-xl p-4">
            <h4 class="text-xs font-semibold uppercase tracking-wider text-indigo-300 mb-2">Key Tradeoffs</h4>
            <ul class="space-y-1.5 text-xs text-slate-200 list-disc pl-4">${syn.key_tradeoffs.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
          </div>
          <div class="bg-[#070b14]/80 border border-rose-500/20 rounded-xl p-4">
            <h4 class="text-xs font-semibold uppercase tracking-wider text-rose-300 mb-2">Contradictions & Gaps</h4>
            <ul class="space-y-1.5 text-xs text-slate-200 list-disc pl-4">${syn.contradictions_or_gaps.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
          </div>
          <div class="bg-[#070b14]/80 border border-cyan-500/20 rounded-xl p-4">
            <h4 class="text-xs font-semibold uppercase tracking-wider text-cyan-300 mb-2">When to Choose Each</h4>
            <ul class="space-y-1.5 text-xs text-slate-200 list-disc pl-4">${syn.when_to_choose_each.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
          </div>
        </div>
      </div>
    `
    : '';

  tabCompare.innerHTML = `
    ${synthesisHtml}
    <div class="bg-[#0d1424] border border-slate-800 rounded-2xl overflow-hidden shadow-xl">
      <div class="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
        <h3 class="text-sm font-semibold text-white">Literature Comparison Matrix (${papers.length} papers)</h3>
        <button id="refresh-compare-btn" type="button" class="text-xs px-3 py-1 rounded-lg bg-cyan-600/20 hover:bg-cyan-600/35 text-cyan-200 border border-cyan-500/40">
          Re-run Matrix
        </button>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full border-collapse">
          <thead>
            <tr>
              <th class="p-3.5 text-left text-xs uppercase tracking-wider text-slate-400 border-b border-slate-800 bg-[#070b14]/70">Dimension</th>
              ${colHeaders}
            </tr>
          </thead>
          <tbody>
            ${buildRow('Impact & Velocity', (p) => `<span class="px-2 py-0.5 rounded-full border text-[10px] font-semibold ${tierBadgeClass(p.impact_metrics.impact_tier)}">${esc(p.impact_metrics.impact_tier)}</span><div class="mt-1 font-mono">${p.impact_metrics.citation_count.toLocaleString()} cit • ${p.impact_metrics.citations_per_year}/yr • ${p.impact_metrics.computed_impact_score}/100</div>`)}
            ${buildRow('Superseded Radar', (p) => `<span class="px-2 py-0.5 rounded-full border text-[10px] font-semibold ${supersededBadgeInfo(p.lineage.superseded_signal).cls}">${esc(supersededBadgeInfo(p.lineage.superseded_signal).label)}</span>`)}
            ${buildRow('Field & Summary', (p) => p.ai_analysis ? `<div class="text-indigo-300 font-semibold mb-1">${esc(p.ai_analysis.primary_field)}</div>${esc(p.ai_analysis.one_line_summary)}` : esc((p.metadata.abstract || 'N/A').slice(0, 220)))}
            ${buildRow('Methodology', (p) => p.ai_analysis ? `<ul class="list-disc pl-4 space-y-1">${p.ai_analysis.methodology.map((m) => `<li>${esc(m)}</li>`).join('')}</ul>` : '—')}
            ${buildRow('Key Findings', (p) => p.ai_analysis ? `<ul class="list-disc pl-4 space-y-1">${p.ai_analysis.key_findings.map((f) => `<li>${esc(f)}</li>`).join('')}</ul>` : '—')}
            ${buildRow('Datasets (Full Text)', (p) => p.deep_analysis ? `<ul class="list-disc pl-4 space-y-1">${p.deep_analysis.datasets_and_benchmarks.map((d) => `<li>${esc(d)}</li>`).join('')}</ul>` : '<span class="text-slate-500">Run Deep PDF on card</span>')}
            ${buildRow('Limitations (Full Text)', (p) => p.deep_analysis ? `<ul class="list-disc pl-4 space-y-1">${p.deep_analysis.limitations_and_caveats.map((l) => `<li>${esc(l)}</li>`).join('')}</ul>` : '<span class="text-slate-500">Run Deep PDF on card</span>')}
            ${buildRow('Delta vs. Prior Art', (p) => p.ai_analysis ? esc(p.ai_analysis.delta_vs_prior_art) : '—')}
          </tbody>
        </table>
      </div>
    </div>
  `;

  document.getElementById('refresh-compare-btn').addEventListener('click', runCompare);
}

function toggleCompareSelection(paperId) {
  if (selectedCompareIds.has(paperId)) {
    selectedCompareIds.delete(paperId);
  } else {
    if (selectedCompareIds.size >= 4) {
      showBanner('You can compare up to 4 papers at a time.', 'error');
      return;
    }
    selectedCompareIds.add(paperId);
  }
  lastCompareResult = null;
  updateCompareUI();
}

async function runCompare() {
  const ids = Array.from(selectedCompareIds);
  if (ids.length < 2) return;
  hideBanner();
  setLoading(true, 'Comparing...');
  try {
    const resp = await fetch('/api/compare', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paper_ids: ids }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `Compare failed (${resp.status})`);
    }
    lastCompareResult = data;
    emptyState.classList.add('hidden');
    resultsSection.classList.remove('hidden');
    switchTab('compare');
    renderCompareMatrix(data);
  } catch (err) {
    showBanner(err.message, 'error');
  } finally {
    setLoading(false);
  }
}

async function runDeepPdf(paperId, force = false) {
  hideBanner();
  setLoading(true, 'Parsing PDF...');
  const deepBtn = document.getElementById('deep-analyze-btn');
  if (deepBtn) {
    deepBtn.disabled = true;
    deepBtn.textContent = 'Extracting PDF...';
  }
  try {
    const resp = await fetch(`/api/papers/${encodeURIComponent(paperId)}/deep-analyze?force=${force}`, {
      method: 'POST',
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `Deep PDF analysis failed (${resp.status})`);
    }
    renderCard(data);
    loadHistory();
  } catch (err) {
    showBanner(err.message, 'error');
    if (deepBtn) {
      deepBtn.disabled = false;
      deepBtn.textContent = 'Deep Analyze PDF →';
    }
  } finally {
    setLoading(false);
  }
}

function pivotToPaper(targetUrl) {
  if (currentCard) {
    navStack.push({ paperId: currentCard.paper_id, title: currentCard.metadata.title, url: currentCard.canonical_url });
    updateBackButton();
  }
  urlInput.value = targetUrl;
  runAnalysis(targetUrl, false);
  switchTab('card');
}

async function triggerTitleSearch(query) {
  const q = query.trim();
  if (q.length < 2 || looksLikeDirectIdentifier(q)) {
    searchDropdown.classList.add('hidden');
    return;
  }

  if (activeSearchController) activeSearchController.abort();
  activeSearchController = new AbortController();
  searchSpinner.classList.remove('hidden');

  try {
    const resp = await fetch(`/api/search?q=${encodeURIComponent(q)}&limit=7`, {
      signal: activeSearchController.signal,
    });
    if (!resp.ok) return;
    const items = await resp.json();
    if (!items.length) {
      searchDropdown.innerHTML = '<div class="px-4 py-3 text-xs text-slate-400">No matching papers found on OpenAlex.</div>';
      searchDropdown.classList.remove('hidden');
      return;
    }

    searchDropdown.innerHTML = items
      .map(
        (item) => `
        <button type="button" class="search-result-btn w-full text-left px-4 py-3 hover:bg-slate-800/80 transition flex items-start justify-between gap-3" data-url="${esc(item.url)}">
          <div class="space-y-0.5 min-w-0">
            <div class="text-sm font-medium text-white leading-snug">${esc(item.title)}</div>
            <div class="text-xs text-slate-400 truncate">
              ${esc(item.authors.join(', ') || 'Unknown authors')} • ${esc(item.venue || 'Unknown')} (${esc(item.year || '?')})
            </div>
          </div>
          <div class="shrink-0 flex flex-col items-end gap-1 text-[11px] font-mono">
            <span class="text-indigo-300">${item.citation_count.toLocaleString()} cit</span>
            ${item.has_oa_pdf ? '<span class="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 text-[10px]">OA PDF</span>' : ''}
          </div>
        </button>
      `
      )
      .join('');
    searchDropdown.classList.remove('hidden');

    searchDropdown.querySelectorAll('.search-result-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        searchDropdown.classList.add('hidden');
        urlInput.value = btn.dataset.url;
        runAnalysis(btn.dataset.url, false);
      });
    });
  } catch (err) {
    if (err.name !== 'AbortError') {
      searchDropdown.classList.add('hidden');
    }
  } finally {
    searchSpinner.classList.add('hidden');
  }
}

async function loadHistory() {
  try {
    const resp = await fetch('/api/papers?limit=25');
    if (!resp.ok) return;
    const items = await resp.json();
    if (!items.length) {
      historyList.innerHTML = '<p class="text-xs text-slate-500 py-4 text-center">No cached papers yet.</p>';
      return;
    }

    historyList.innerHTML = items
      .map((item) => {
        const checked = selectedCompareIds.has(item.paper_id);
        return `
          <div class="p-2.5 rounded-xl bg-[#070b14]/80 hover:bg-slate-800/70 border ${checked ? 'border-cyan-500/50' : 'border-slate-800/90'} transition flex items-start gap-2.5">
            <input type="checkbox" class="compare-checkbox mt-1 rounded border-slate-600 bg-slate-900 text-cyan-500 focus:ring-0 cursor-pointer" data-id="${esc(item.paper_id)}" ${checked ? 'checked' : ''} />
            <button type="button" class="history-item flex-1 text-left min-w-0 space-y-1" data-id="${esc(item.paper_id)}">
              <div class="text-xs font-medium text-slate-200 line-clamp-2 leading-snug">${esc(item.title)}</div>
              <div class="flex flex-wrap items-center justify-between gap-1 text-[10px] text-slate-400">
                <span>${esc(item.year || '?')} • ${item.citation_count.toLocaleString()} cit</span>
                <div class="flex items-center gap-1">
                  ${item.has_deep_analysis ? '<span class="px-1 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">PDF</span>' : ''}
                  <span class="px-1.5 py-0.5 rounded border ${tierBadgeClass(item.impact_tier)}">${esc(item.impact_tier)}</span>
                </div>
              </div>
            </button>
          </div>
        `;
      })
      .join('');

    historyList.querySelectorAll('.history-item').forEach((btn) => {
      btn.addEventListener('click', () => loadCachedPaper(btn.dataset.id));
    });
    historyList.querySelectorAll('.compare-checkbox').forEach((cb) => {
      cb.addEventListener('change', () => {
        toggleCompareSelection(cb.dataset.id);
        loadHistory();
      });
    });
  } catch {
    // Ignore transient errors
  }
}

async function loadCachedPaper(paperId) {
  hideBanner();
  setLoading(true, 'Loading...');
  try {
    const resp = await fetch(`/api/papers/${encodeURIComponent(paperId)}`);
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `Failed to load paper (${resp.status})`);
    }
    const card = await resp.json();
    urlInput.value = card.canonical_url;
    renderCard(card);
    switchTab('card');
  } catch (err) {
    showBanner(err.message, 'error');
  } finally {
    setLoading(false);
  }
}

async function runAnalysis(url, forceRefresh) {
  hideBanner();
  searchDropdown.classList.add('hidden');
  setLoading(true, 'Resolving...');
  try {
    const resp = await fetch('/api/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url, force_refresh: forceRefresh }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `Request failed (${resp.status})`);
    }
    renderCard(data);
    loadHistory();
  } catch (err) {
    showBanner(err.message, 'error');
  } finally {
    setLoading(false);
  }
}

async function checkHealth() {
  try {
    const resp = await fetch('/health');
    if (!resp.ok) return;
    const data = await resp.json();
    const llmBadge = document.getElementById('llm-badge');

    llmBadge.textContent = data.gemini_configured ? 'AI Synthesis: Ready' : 'Metadata-Only Mode';
    llmBadge.className = data.gemini_configured
      ? 'px-2.5 py-1 rounded-full bg-indigo-500/15 text-indigo-300 border border-indigo-500/40'
      : 'px-2.5 py-1 rounded-full bg-slate-800 text-slate-400 border border-slate-700';
  } catch {
    // Ignore
  }
}

urlInput.addEventListener('input', () => {
  clearTimeout(searchDebounceTimer);
  const val = urlInput.value.trim();
  if (val.length < 3 || looksLikeDirectIdentifier(val)) {
    searchDropdown.classList.add('hidden');
    return;
  }
  searchDebounceTimer = setTimeout(() => triggerTitleSearch(val), 480);
});

document.addEventListener('click', (e) => {
  if (!searchDropdown.contains(e.target) && e.target !== urlInput) {
    searchDropdown.classList.add('hidden');
  }
});

analyzeForm.addEventListener('submit', (e) => {
  e.preventDefault();
  const val = urlInput.value.trim();
  if (!val) return;
  if (!looksLikeDirectIdentifier(val)) {
    triggerTitleSearch(val);
    return;
  }
  runAnalysis(val, forceRefreshCheckbox.checked);
});

document.querySelectorAll('.sample-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    urlInput.value = btn.dataset.url;
    runAnalysis(btn.dataset.url, false);
  });
});

document.querySelectorAll('.tab-btn').forEach((btn) => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

copyJsonBtn.addEventListener('click', async () => {
  if (!currentCard) return;
  await navigator.clipboard.writeText(JSON.stringify(currentCard, null, 2));
  copyJsonBtn.textContent = 'Copied!';
  setTimeout(() => (copyJsonBtn.textContent = 'Copy JSON'), 1500);
});

backNavBtn.addEventListener('click', () => {
  const prev = navStack.pop();
  updateBackButton();
  if (prev) loadCachedPaper(prev.paperId);
});

sidebarCompareBtn.addEventListener('click', runCompare);
headerCompareBtn.addEventListener('click', runCompare);
refreshHistoryBtn.addEventListener('click', loadHistory);

checkHealth();
loadHistory();
updateCompareUI();
