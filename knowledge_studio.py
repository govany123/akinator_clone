"""Standalone localhost-only UI & API for Akinator Knowledge Studio.

Strict three-layer workflow:
1. Read-only Source DB (never modified directly)
2. Isolated Working Copy (.studio_workspace/working.db)
3. Validated Approved Export (.studio_workspace/exports/...)
"""
from __future__ import annotations

import argparse
import os
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
import uvicorn

import kb_optimizer
from knowledge_studio_core import KnowledgeStudioWorkspace

DEFAULT_WORKSPACE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".studio_workspace")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class EntityMergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep_id: int
    merge_id: int
    proposal_key: str | None = None


class QuestionMergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep_id: int
    retire_id: int
    proposal_key: str | None = None


class RejectProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_key: str
    category: str
    note: str = ""


class UnrejectProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_key: str


class EntityMetadataRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str = ""


class WeightUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: int
    weight: float
    state: Literal["known", "unknown"] = "known"
    proposal_key: str | None = None


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision_id: int


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    output_path: str | None = None


class BenchmarkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trials: int = Field(default=50, ge=1, le=304)
    seed: int = 42


_STUDIO_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Akinator Knowledge Studio (Local Only)</title>
<style>
  :root {
    --bg: #0b1020; --panel: #131b31; --panel-2: #19233f; --border: #2b3962;
    --text: #f1f5f9; --muted: #94a3b8; --gold: #f59e0b; --green: #10b981;
    --red: #ef4444; --blue: #3b82f6;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, Tahoma, sans-serif; background: var(--bg); color: var(--text); }
  #loading-bar { height: 3px; width: 100%; background: linear-gradient(90deg, var(--gold), var(--blue), var(--green)); position: fixed; top: 0; left: 0; z-index: 99; display: none; animation: slide 1.1s linear infinite; background-size: 200% 100%; }
  @keyframes slide { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }
  header { padding: 14px 20px; background: var(--panel); border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }
  .title { font-size: 1.15rem; font-weight: 800; color: var(--gold); }
  .layer-pill { font-size: 0.78rem; padding: 4px 10px; border-radius: 999px; background: var(--panel-2); border: 1px solid var(--border); color: var(--muted); }
  .nav { display: flex; flex-wrap: wrap; gap: 6px; padding: 12px 20px; background: #0f1629; border-bottom: 1px solid var(--border); }
  .tab { background: var(--panel-2); color: var(--muted); border: 1px solid var(--border); padding: 8px 14px; border-radius: 10px; cursor: pointer; font-weight: 600; }
  .tab.active { background: rgba(245, 158, 11, 0.16); border-color: var(--gold); color: var(--gold); }
  main { max-width: 1260px; margin: 0 auto; padding: 18px 20px 56px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 16px; margin-bottom: 16px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(165px, 1fr)); gap: 10px; margin-bottom: 16px; }
  .stat { background: var(--panel-2); border: 1px solid var(--border); border-radius: 12px; padding: 12px; }
  .stat-val { font-size: 1.35rem; font-weight: 800; color: var(--gold); }
  .stat-lbl { font-size: 0.8rem; color: var(--muted); }
  table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
  th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
  th { color: var(--muted); font-weight: 700; }
  .table-wrap { overflow-x: auto; }
  .rtl { direction: rtl; unicode-bidi: plaintext; }
  .btn { padding: 6px 11px; border-radius: 8px; border: 1px solid var(--border); background: var(--panel-2); color: var(--text); cursor: pointer; font-weight: 600; font-size: 0.82rem; }
  .btn:hover:not(:disabled) { opacity: 0.9; }
  .btn:disabled { opacity: 0.5; cursor: not-allowed; }
  .btn-ok { background: rgba(16, 185, 129, 0.2); border-color: var(--green); color: #6ee7b7; }
  .btn-bad { background: rgba(239, 68, 68, 0.2); border-color: var(--red); color: #fca5a5; }
  .btn-warn { background: rgba(245, 158, 11, 0.2); border-color: var(--gold); color: #fcd34d; }
  .btn-blue { background: rgba(59, 130, 246, 0.2); border-color: var(--blue); color: #93c5fd; }
  .badge { font-size: 0.74rem; padding: 2px 8px; border-radius: 999px; font-weight: 700; border: 1px solid var(--border); display: inline-block; }
  .b-pending { color: #fcd34d; background: rgba(245, 158, 11, 0.14); }
  .b-approved { color: #6ee7b7; background: rgba(16, 185, 129, 0.14); }
  .b-rejected { color: #fca5a5; background: rgba(239, 68, 68, 0.14); }
  .b-info { color: #93c5fd; background: rgba(59, 130, 246, 0.14); }
  .banner { padding: 10px 14px; border-radius: 10px; margin-bottom: 14px; font-size: 0.9rem; display: none; }
  .banner.show { display: block; }
  .banner.ok { background: rgba(16, 185, 129, 0.16); border: 1px solid var(--green); color: #a7f3d0; }
  .banner.err { background: rgba(239, 68, 68, 0.16); border: 1px solid var(--red); color: #fecaca; }
  .banner.warn { background: rgba(245, 158, 11, 0.16); border: 1px solid var(--gold); color: #fde68a; }
  input, select { background: #0d1324; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 7px 10px; font-size: 0.88rem; }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .muted { color: var(--muted); }
  .bar-track { width: 100%; height: 8px; border-radius: 999px; background: #0d1324; border: 1px solid var(--border); overflow: hidden; margin: 8px 0; }
  .bar-fill { height: 100%; background: linear-gradient(90deg, var(--blue), var(--green)); }
</style>
</head>
<body>
<div id="loading-bar"></div>
<header>
  <div>
    <div class="title">Akinator Knowledge Studio — Local 3-Layer Manager</div>
    <div class="muted" style="font-size:0.8rem">Strict offline isolation: Source DB (RO) → Working Copy (RW + Snapshots) → Validated Export</div>
  </div>
  <div class="row">
    <span class="layer-pill" id="pill-source">Source: loading...</span>
    <span class="layer-pill" id="pill-working">Working: loading...</span>
  </div>
</header>

<div class="nav">
  <button class="tab active" onclick="showTab('dashboard', this)">Dashboard & Export</button>
  <button class="tab" onclick="showTab('proposals', this)">Proposal Explorer</button>
  <button class="tab" onclick="showTab('dup-entities', this)">Duplicate Entities</button>
  <button class="tab" onclick="showTab('dup-questions', this)">Similar Questions</button>
  <button class="tab" onclick="showTab('gaps', this)">Gaps & Inconsistencies</button>
  <button class="tab" onclick="showTab('inspector', this)">Entity Inspector</button>
  <button class="tab" onclick="showTab('benchmark', this)">Benchmark Gate</button>
  <button class="tab" onclick="showTab('history', this)">History & Rollback</button>
</div>

<main>
  <div id="banner" class="banner"></div>

  <section id="tab-dashboard" class="tab-panel">
    <div class="grid" id="dash-stats"></div>
    <div class="card">
      <h3 style="margin-top:0">Three-Layer Workflow & Export</h3>
      <p class="muted" id="layer-paths"></p>
      <div id="dash-benchmark-gate" class="banner" style="margin-bottom:12px"></div>
      <div class="row">
        <input id="export-path" type="text" style="min-width:340px;flex:1" placeholder="Optional custom export file path (blank = .studio_workspace/exports/database_approved_TIMESTAMP.db)" />
        <button class="btn btn-ok" onclick="exportApproved()">Validate & Export Approved DB</button>
        <button class="btn btn-warn" onclick="resetWorkspace()">Reset Working Copy from Source</button>
      </div>
      <div id="export-result" class="muted" style="margin-top:10px;font-size:0.85rem"></div>
    </div>
    <div class="card">
      <h3 style="margin-top:0">Real-Person Confusion Clusters</h3>
      <div id="dash-clusters"></div>
    </div>
  </section>

  <section id="tab-proposals" class="tab-panel" style="display:none">
    <div class="card">
      <h3 style="margin-top:0">Filter, Sort & Review All Proposals</h3>
      <div class="row" style="margin-bottom:12px">
        <select id="prop-category" onchange="loadProposals(1)">
          <option value="all">All Categories</option>
          <option value="duplicate_entity">Duplicate Entities</option>
          <option value="duplicate_question">Duplicate Questions</option>
          <option value="inconsistent_pattern">Inconsistent Patterns</option>
          <option value="weight_normalization">Weight Normalizations</option>
          <option value="poor_question">Poor Coverage Questions</option>
          <option value="missing_backfill">Missing Knowledge Backfill</option>
        </select>
        <select id="prop-priority" onchange="loadProposals(1)">
          <option value="all">All Priorities</option>
          <option value="P0">P0 (Critical)</option>
          <option value="P1">P1 (High)</option>
          <option value="P2">P2 (Medium)</option>
        </select>
        <select id="prop-status" onchange="loadProposals(1)">
          <option value="pending">Pending</option>
          <option value="all">All Statuses</option>
          <option value="approved">Approved</option>
          <option value="rejected">Rejected</option>
        </select>
        <select id="prop-min-conf" onchange="loadProposals(1)">
          <option value="0">Confidence >= 0.0</option>
          <option value="0.75">Confidence >= 0.75</option>
          <option value="0.85">Confidence >= 0.85</option>
          <option value="0.95">Confidence >= 0.95</option>
        </select>
        <select id="prop-sort" onchange="loadProposals(1)">
          <option value="priority">Sort: Priority</option>
          <option value="confidence_desc">Sort: Confidence (High → Low)</option>
          <option value="confidence_asc">Sort: Confidence (Low → High)</option>
          <option value="status">Sort: Review Status</option>
        </select>
        <input id="prop-q" type="text" placeholder="Search proposal text or ID..." style="flex:1;min-width:180px" onkeydown="if(event.key==='Enter') loadProposals(1)" />
        <button class="btn btn-blue" onclick="loadProposals(1)">Apply</button>
      </div>
      <div id="proposals-table" class="table-wrap"></div>
      <div class="row" style="margin-top:12px;justify-content:space-between">
        <span id="prop-pager-info" class="muted"></span>
        <div class="row">
          <button id="prop-prev" class="btn" onclick="loadProposals(PROP_PAGE - 1)">Prev</button>
          <button id="prop-next" class="btn" onclick="loadProposals(PROP_PAGE + 1)">Next</button>
        </div>
      </div>
    </div>
  </section>

  <section id="tab-dup-entities" class="tab-panel" style="display:none">
    <div id="merge-preview-box" class="card" style="display:none"></div>
    <div class="card">
      <h3 style="margin-top:0">Duplicate Entity Proposals</h3>
      <div id="dup-entities-table" class="table-wrap"></div>
    </div>
  </section>

  <section id="tab-dup-questions" class="tab-panel" style="display:none">
    <div id="q-preview-box" class="card" style="display:none"></div>
    <div class="card">
      <h3 style="margin-top:0">Similar / Near-Duplicate Questions</h3>
      <div id="dup-questions-table" class="table-wrap"></div>
    </div>
  </section>

  <section id="tab-gaps" class="tab-panel" style="display:none">
    <div class="card">
      <h3 style="margin-top:0">Suspicious Weights & Inconsistent Answer Patterns</h3>
      <div id="inconsistencies-table" class="table-wrap"></div>
    </div>
    <div class="card">
      <h3 style="margin-top:0">Non-Discrete Weight Normalizations (Manual Approve / Reject)</h3>
      <div id="weight-norms-table" class="table-wrap"></div>
    </div>
    <div class="card">
      <h3 style="margin-top:0">Poor-Coverage Questions & Sparse Entities</h3>
      <div id="gaps-content" class="table-wrap"></div>
    </div>
  </section>

  <section id="tab-inspector" class="tab-panel" style="display:none">
    <div class="card">
      <div class="row">
        <input id="ent-search" type="text" placeholder="Search entity name/description..." style="flex:1;min-width:220px" onkeydown="if(event.key==='Enter') searchEntities()" />
        <button class="btn btn-blue" onclick="searchEntities()">Search Entities</button>
      </div>
      <div id="ent-list" class="table-wrap" style="margin-top:12px"></div>
    </div>
    <div id="ent-detail" class="card" style="display:none"></div>
  </section>

  <section id="tab-benchmark" class="tab-panel" style="display:none">
    <div class="card">
      <h3 style="margin-top:0">Source vs. Working Copy Benchmark (Identical Sampled Entities)</h3>
      <p class="muted">Evaluates the read-only source DB against the working copy on the exact same sampled entity IDs using SessionEvaluator without modifying any data.</p>
      <div class="row">
        <label>Trials: <input id="bm-trials" type="number" value="50" min="1" max="304" style="width:90px" /></label>
        <label>Seed: <input id="bm-seed" type="number" value="42" style="width:90px" /></label>
        <button id="bm-run-btn" class="btn btn-ok" onclick="runBenchmark()">Run Comparison Benchmark</button>
      </div>
      <div id="benchmark-result" style="margin-top:14px"></div>
    </div>
  </section>

  <section id="tab-history" class="tab-panel" style="display:none">
    <div class="card">
      <h3 style="margin-top:0">Working Copy Change History & Full-State Rollback</h3>
      <div id="history-table" class="table-wrap"></div>
    </div>
  </section>
</main>

<script>
let ANALYSIS = null;
let CURRENT_ENTITY_ID = null;
let CURRENT_ENTITY_FILTER = 'all';
let PROP_PAGE = 1;
let BUSY_COUNT = 0;

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function showMsg(text, isErr = false) {
  const el = document.getElementById('banner');
  el.textContent = text;
  el.className = 'banner show ' + (isErr ? 'err' : 'ok');
}

function setBusy(delta) {
  BUSY_COUNT = Math.max(0, BUSY_COUNT + delta);
  document.getElementById('loading-bar').style.display = BUSY_COUNT > 0 ? 'block' : 'none';
}

async function api(path, opts = {}) {
  setBusy(1);
  try {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    return data;
  } finally {
    setBusy(-1);
  }
}

function showTab(name, btn) {
  document.querySelectorAll('.tab-panel').forEach(p => p.style.display = 'none');
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).style.display = 'block';
  if (btn) btn.classList.add('active');
  if (name === 'proposals') loadProposals(PROP_PAGE);
  if (name === 'inspector' && !document.getElementById('ent-list').innerHTML) searchEntities();
  if (name === 'benchmark') loadLastBenchmark();
  if (name === 'history') loadHistory();
}

function statusBadge(st) {
  const cls = st === 'approved' ? 'b-approved' : (st === 'rejected' ? 'b-rejected' : 'b-pending');
  return `<span class="badge ${cls}">${esc(st)}</span>`;
}

async function loadAnalysis() {
  ANALYSIS = await api('/api/analysis');
  const st = ANALYSIS.studio_status;
  const ov = ANALYSIS.overview;
  document.getElementById('pill-source').textContent = 'Source (RO): ' + st.layer_1_source_db;
  document.getElementById('pill-working').textContent = 'Working: ' + st.layer_2_working_db;
  document.getElementById('layer-paths').innerHTML =
    `<strong>Layer 1 (Read-Only):</strong> <code>${esc(st.layer_1_source_db)}</code> (SHA256: <code>${esc((st.layer_1_source_sha256||'').slice(0,12))}...</code>)<br>` +
    `<strong>Layer 2 (Working Copy):</strong> <code>${esc(st.layer_2_working_db)}</code> (Integrity: <code>${esc(st.validation.integrity)}</code>, FK violations: <code>${esc(st.validation.foreign_key_violations)}</code>)<br>` +
    `<strong>Layer 3 (Exports Dir):</strong> <code>${esc(st.layer_3_exports_dir)}</code>`;

  const gateEl = document.getElementById('dash-benchmark-gate');
  if (!st.benchmark_summary) {
    gateEl.className = 'banner show warn';
    gateEl.textContent = 'Benchmark not run yet for this working copy. Run Benchmark Gate before final export.';
  } else if (st.benchmark_summary.has_regressions) {
    gateEl.className = 'banner show err';
    gateEl.textContent = 'Benchmark Regression Warning: ' + st.benchmark_summary.regressions.join(' | ');
  } else if (st.benchmark_summary.is_stale) {
    gateEl.className = 'banner show warn';
    gateEl.textContent = 'Working copy changed since last benchmark. Re-run Benchmark Gate to verify latest edits.';
  } else {
    const d = st.benchmark_summary.deltas;
    gateEl.className = 'banner show ok';
    gateEl.textContent = `Benchmark Gate Clear (Top-1 delta: ${d.top1_pct >= 0 ? '+' : ''}${d.top1_pct} pp, Avg Q delta: ${d.avg_questions >= 0 ? '+' : ''}${d.avg_questions}).`;
  }

  document.getElementById('dash-stats').innerHTML = [
    ['Entities', ov.entities],
    ['Real Persons', ov.real_person_entities],
    ['Questions', ov.questions],
    ['Known Weights', ov.weight_states.known || 0],
    ['Avg Known / Entity', ov.avg_known_per_entity],
    ['Avg Known / Real', ov.avg_known_per_real_entity],
    ['Dup Entities', ANALYSIS.duplicate_entities.length],
    ['Inconsistencies', (ANALYSIS.inconsistent_patterns || []).length],
    ['Approved / Rejected', `${st.approved_count} / ${st.rejected_count}`],
  ].map(([lbl, val]) => `<div class="stat"><div class="stat-val">${esc(val)}</div><div class="stat-lbl">${esc(lbl)}</div></div>`).join('');

  renderClusters();
  renderDupEntities();
  renderDupQuestions();
  renderGaps();
}

async function loadProposals(page = 1) {
  PROP_PAGE = Math.max(1, page);
  const params = new URLSearchParams({
    category: document.getElementById('prop-category').value,
    priority: document.getElementById('prop-priority').value,
    status: document.getElementById('prop-status').value,
    min_confidence: document.getElementById('prop-min-conf').value,
    sort_by: document.getElementById('prop-sort').value,
    q: document.getElementById('prop-q').value.trim(),
    page: String(PROP_PAGE),
    page_size: '20',
  });
  const res = await api('/api/proposals?' + params.toString());
  PROP_PAGE = res.page;
  document.getElementById('prop-pager-info').textContent = `Showing page ${res.page} of ${res.total_pages} (${res.total} matching proposals)`;
  document.getElementById('prop-prev').disabled = res.page <= 1;
  document.getElementById('prop-next').disabled = res.page >= res.total_pages;

  document.getElementById('proposals-table').innerHTML = res.items.length ? `<table>
    <tr><th>Priority</th><th>Category</th><th>Conf</th><th>Status</th><th>Item & Reason</th><th>Actions</th></tr>
    ${res.items.map(it => {
      let acts = '';
      if (it.category === 'duplicate_entity') {
        acts += `<button class="btn btn-blue" onclick="previewFromExplorer('entity',${it.keep_entity_id},${it.merge_entity_id},'${esc(it.proposal_key)}')">Preview</button> `;
      } else if (it.category === 'duplicate_question') {
        acts += `<button class="btn btn-blue" onclick="previewFromExplorer('question',${it.keep_question_id},${it.retire_question_id},'${esc(it.proposal_key)}')">Preview</button> `;
      } else if (it.category === 'weight_normalization' && it.review_status === 'pending') {
        acts += `<button class="btn btn-ok" onclick="approveWeightNorm(${it.entity_id},${it.question_id},${it.suggested_weight},'${esc(it.proposal_key)}')">Approve</button> `;
      } else if (it.entity_id) {
        acts += `<button class="btn btn-blue" onclick="openEntityFromAny(${it.entity_id})">Inspect</button> `;
      }
      if (it.review_status === 'pending' && it.proposal_key) {
        acts += `<button class="btn btn-bad" onclick="rejectProposal('${esc(it.proposal_key)}','${esc(it.category)}')">Reject</button>`;
      }
      return `<tr>
        <td><code>${esc(it.priority)}</code></td>
        <td><code>${esc(it.category)}</code></td>
        <td>${esc(it.confidence ?? '-')}</td>
        <td>${statusBadge(it.review_status || 'pending')}</td>
        <td><div class="rtl"><strong>${esc(it.title)}</strong></div><div class="muted">${esc(it.reason)}</div></td>
        <td class="row">${acts}</td>
      </tr>`;
    }).join('')}
  </table>` : '<p class="muted">No proposals match the current filters.</p>';
}

function previewFromExplorer(kind, keepId, otherId, key) {
  if (kind === 'entity') {
    showTab('dup-entities', document.querySelectorAll('.tab')[2]);
    previewEntityMerge(keepId, otherId, key);
  } else {
    showTab('dup-questions', document.querySelectorAll('.tab')[3]);
    previewQuestionMerge(keepId, otherId, key);
  }
}

function renderClusters() {
  const clusters = ANALYSIS.hard_to_distinguish_entities.confusion_clusters.filter(c => c.is_real_person_cluster);
  document.getElementById('dash-clusters').innerHTML = clusters.slice(0, 10).map(c =>
    `<div style="padding:8px 0;border-bottom:1px solid var(--border)">
      <strong>[${esc(c.priority)}] ${esc(c.member_count)} real persons (avg ${esc(c.avg_known_answers)} known):</strong>
      <span class="rtl">${c.members.map(m => esc(m.id + ': ' + m.name)).join(' • ')}</span>
    </div>`
  ).join('') || '<p class="muted">No confusion clusters detected.</p>';
}

function renderDupEntities() {
  const rows = ANALYSIS.duplicate_entities;
  if (!rows.length) { document.getElementById('dup-entities-table').innerHTML = '<p class="muted">No duplicate entities pending.</p>'; return; }
  document.getElementById('dup-entities-table').innerHTML = `<table>
    <tr><th>Status</th><th>Conf</th><th>Keep</th><th>Merge</th><th>Stats</th><th>Reason</th><th>Actions</th></tr>
    ${rows.map(p => `<tr>
      <td>${statusBadge(p.review_status)}</td>
      <td>${esc(p.confidence)}</td>
      <td class="rtl"><code>${esc(p.keep_entity_id)}</code> ${esc(p.keep_entity_name)}</td>
      <td class="rtl"><code>${esc(p.merge_entity_id)}</code> ${esc(p.merge_entity_name)}</td>
      <td>sim=${esc(p.stats.similarity)}<br>known ${esc(p.stats.keep_known)}/${esc(p.stats.merge_known)} (+${esc(p.stats.transferable_known)})</td>
      <td>${esc(p.reason)}</td>
      <td class="row">
        <button class="btn btn-blue" onclick="previewEntityMerge(${p.keep_entity_id},${p.merge_entity_id},'${esc(p.proposal_key)}')">Preview</button>
        ${p.review_status === 'pending' ? `<button class="btn btn-bad" onclick="rejectProposal('${esc(p.proposal_key)}','duplicate_entity')">Reject</button>` : ''}
      </td>
    </tr>`).join('')}
  </table>`;
}

async function previewEntityMerge(keepId, mergeId, key) {
  try {
    const pv = await api(`/api/entities/merge-preview?keep_id=${keepId}&merge_id=${mergeId}`);
    const ba = pv.before_after;
    const box = document.getElementById('merge-preview-box');
    box.style.display = 'block';
    box.innerHTML = `<h3 style="margin-top:0">Entity Merge Preview: [${keepId}] ← [${mergeId}]</h3>
      <p class="rtl"><strong>Keep:</strong> ${esc(pv.keep_entity.name)} (${esc(pv.keep_entity.description)})<br>
      <strong>Merge & Delete:</strong> ${esc(pv.merge_entity.name)} (${esc(pv.merge_entity.description)})</p>
      <div class="grid">
        <div class="stat"><div class="stat-val">${esc(ba.entities_before)} → ${esc(ba.entities_after)}</div><div class="stat-lbl">Total Entities</div></div>
        <div class="stat"><div class="stat-val">${esc(ba.keep_known_before)} → ${esc(ba.keep_known_after)}</div><div class="stat-lbl">Keep Entity Known Qs</div></div>
        <div class="stat"><div class="stat-val">+${esc(pv.stats.transferable_count)} / ${esc(pv.stats.conflict_count)}</div><div class="stat-lbl">Transfer / Conflict</div></div>
        <div class="stat"><div class="stat-val">${esc(ba.fk_references_repointed)}</div><div class="stat-lbl">FK Refs Repointed</div></div>
      </div>
      ${pv.transferable_weights.length ? `<details style="margin-bottom:8px"><summary>Transferable Weights (${pv.transferable_weights.length})</summary><table><tr><th>Q#</th><th>Question</th><th>Weight</th></tr>${pv.transferable_weights.slice(0,20).map(w=>`<tr><td>Q${esc(w.question_id)}</td><td class="rtl">${esc(w.question_text)}</td><td>${esc(w.weight)}</td></tr>`).join('')}</table></details>` : ''}
      ${pv.conflicting_weights.length ? `<details style="margin-bottom:10px"><summary style="color:#fca5a5">Conflicting Weights (${pv.conflicting_weights.length} — kept from target)</summary><table><tr><th>Q#</th><th>Question</th><th>Keep</th><th>Merge</th></tr>${pv.conflicting_weights.map(c=>`<tr><td>Q${esc(c.question_id)}</td><td class="rtl">${esc(c.question_text)}</td><td>${esc(c.keep_weight)}</td><td>${esc(c.merge_weight)}</td></tr>`).join('')}</table></details>` : ''}
      <div class="row">
        <button class="btn btn-ok" onclick="approveEntityMerge(${keepId},${mergeId},'${esc(key)}')">Approve & Apply Merge</button>
        <button class="btn" onclick="document.getElementById('merge-preview-box').style.display='none'">Close Preview</button>
      </div>`;
  } catch (e) { showMsg(e.message, true); }
}

async function approveEntityMerge(keepId, mergeId, key) {
  try {
    const res = await api('/api/entities/merge', { method: 'POST', body: JSON.stringify({ keep_id: keepId, merge_id: mergeId, proposal_key: key }) });
    document.getElementById('merge-preview-box').style.display = 'none';
    showMsg(res.summary);
    await loadAnalysis();
  } catch (e) { showMsg(e.message, true); }
}

function renderDupQuestions() {
  const rows = ANALYSIS.duplicate_questions;
  document.getElementById('dup-questions-table').innerHTML = `<table>
    <tr><th>Status</th><th>Conf</th><th>Keep</th><th>Retire</th><th>Stats</th><th>Actions</th></tr>
    ${rows.slice(0, 40).map(p => `<tr>
      <td>${statusBadge(p.review_status)}</td>
      <td>${esc(p.confidence)}</td>
      <td class="rtl"><code>Q${esc(p.keep_question_id)}</code> ${esc(p.keep_question_text)}</td>
      <td class="rtl"><code>Q${esc(p.retire_question_id)}</code> ${esc(p.retire_question_text)}</td>
      <td>sim=${esc(p.stats.similarity)}<br>known ${esc(p.stats.keep_known)}/${esc(p.stats.retire_known)} (+${esc(p.stats.transferable_known)})</td>
      <td class="row">
        <button class="btn btn-blue" onclick="previewQuestionMerge(${p.keep_question_id},${p.retire_question_id},'${esc(p.proposal_key)}')">Preview</button>
        ${p.review_status === 'pending' ? `<button class="btn btn-bad" onclick="rejectProposal('${esc(p.proposal_key)}','duplicate_question')">Reject</button>` : ''}
      </td>
    </tr>`).join('')}
  </table>`;
}

async function previewQuestionMerge(keepId, retireId, key) {
  try {
    const pv = await api(`/api/questions/merge-preview?keep_id=${keepId}&retire_id=${retireId}`);
    const ba = pv.before_after;
    const box = document.getElementById('q-preview-box');
    box.style.display = 'block';
    box.innerHTML = `<h3 style="margin-top:0">Question Merge Preview: Q${keepId} ← Q${retireId}</h3>
      <p class="rtl"><strong>Keep:</strong> ${esc(pv.keep_question.text)}<br><strong>Retire:</strong> ${esc(pv.retire_question.text)}</p>
      <div class="grid">
        <div class="stat"><div class="stat-val">${esc(ba.questions_before)} → ${esc(ba.questions_after)}</div><div class="stat-lbl">Total Questions</div></div>
        <div class="stat"><div class="stat-val">${esc(ba.keep_known_before)} → ${esc(ba.keep_known_after)}</div><div class="stat-lbl">Keep Question Known</div></div>
        <div class="stat"><div class="stat-val">+${esc(pv.stats.transferable_count)} / ${esc(pv.stats.conflict_count)}</div><div class="stat-lbl">Transfer / Conflict</div></div>
        <div class="stat"><div class="stat-val">${esc(ba.fk_references_repointed)}</div><div class="stat-lbl">FK Refs Repointed</div></div>
      </div>
      ${pv.conflicting_weights.length ? `<details style="margin-bottom:10px"><summary style="color:#fca5a5">Conflicting Entities (${pv.conflicting_weights.length})</summary><table><tr><th>Entity</th><th>Keep</th><th>Retire</th></tr>${pv.conflicting_weights.map(c=>`<tr><td class="rtl">${esc(c.entity_id)}: ${esc(c.entity_name)}</td><td>${esc(c.keep_weight)}</td><td>${esc(c.retire_weight)}</td></tr>`).join('')}</table></details>` : ''}
      <div class="row">
        <button class="btn btn-ok" onclick="approveQuestionMerge(${keepId},${retireId},'${esc(key)}')">Approve & Merge Question</button>
        <button class="btn" onclick="document.getElementById('q-preview-box').style.display='none'">Close</button>
      </div>`;
  } catch (e) { showMsg(e.message, true); }
}

async function approveQuestionMerge(keepId, retireId, key) {
  try {
    const res = await api('/api/questions/merge', { method: 'POST', body: JSON.stringify({ keep_id: keepId, retire_id: retireId, proposal_key: key }) });
    document.getElementById('q-preview-box').style.display = 'none';
    showMsg(res.summary);
    await loadAnalysis();
  } catch (e) { showMsg(e.message, true); }
}

function renderGaps() {
  const inc = ANALYSIS.inconsistent_patterns || [];
  document.getElementById('inconsistencies-table').innerHTML = inc.length ? `<table>
    <tr><th>Priority</th><th>Entity</th><th>Summary & Reason</th><th>Inspect</th></tr>
    ${inc.slice(0, 40).map(f => `<tr>
      <td><code>${esc(f.priority)}</code></td>
      <td class="rtl">${esc(f.entity_id)}: ${esc(f.entity_name)}</td>
      <td><strong>${esc(f.summary)}</strong><br><span class="muted">${esc(f.reason)}</span></td>
      <td><button class="btn btn-blue" onclick="openEntityFromAny(${f.entity_id})">Inspect</button></td>
    </tr>`).join('')}
  </table>` : '<p class="muted">No inconsistent answer patterns detected.</p>';

  const norms = ANALYSIS.suggested_corrections.weight_normalizations;
  document.getElementById('weight-norms-table').innerHTML = norms.length ? `<table>
    <tr><th>Status</th><th>Entity</th><th>Question</th><th>Current → Suggested</th><th>Actions</th></tr>
    ${norms.map(n => `<tr>
      <td>${statusBadge(n.review_status)}</td>
      <td class="rtl">${esc(n.entity_id)}: ${esc(n.entity_name)}</td>
      <td class="rtl">Q${esc(n.question_id)}: ${esc(n.question_text)}</td>
      <td><code>${esc(n.current_weight)}</code> → <code>${esc(n.suggested_weight)}</code></td>
      <td class="row">
        ${n.review_status === 'pending' ? `<button class="btn btn-ok" onclick="approveWeightNorm(${n.entity_id},${n.question_id},${n.suggested_weight},'${esc(n.proposal_key)}')">Approve</button>
        <button class="btn btn-bad" onclick="rejectProposal('${esc(n.proposal_key)}','weight_normalization')">Reject</button>` : ''}
      </td>
    </tr>`).join('')}
  </table>` : '<p class="muted">All known weights follow the discrete scale.</p>';

  const pq = ANALYSIS.poor_coverage_questions.summary;
  const sparse = ANALYSIS.hard_to_distinguish_entities.sparse_entities_lt_25;
  document.getElementById('gaps-content').innerHTML =
    `<p>Dead questions (0 known): <strong>${esc(pq.dead_zero_known)}</strong> | Single-entity (1 known): <strong>${esc(pq.single_entity_known)}</strong> | Zero-variance: <strong>${esc(pq.zero_variance_multi)}</strong></p>` +
    `<table><tr><th>ID</th><th>Entity</th><th>Real?</th><th>Known</th><th>Inspect</th></tr>` +
    sparse.map(s => `<tr><td>${esc(s.entity_id)}</td><td class="rtl">${esc(s.name)}</td><td>${s.is_real_person ? 'Yes' : 'No'}</td><td>${esc(s.known_count)}</td>
      <td><button class="btn btn-blue" onclick="openEntityFromAny(${s.entity_id})">Inspect & Edit</button></td></tr>`).join('') + `</table>`;
}

async function approveWeightNorm(eid, qid, val, key) {
  try {
    const res = await api(`/api/entities/${eid}/weight`, { method: 'POST', body: JSON.stringify({ question_id: qid, weight: val, state: 'known', proposal_key: key }) });
    showMsg(res.summary);
    await loadAnalysis();
    if (document.getElementById('tab-proposals').style.display !== 'none') await loadProposals(PROP_PAGE);
  } catch (e) { showMsg(e.message, true); }
}

async function rejectProposal(key, category) {
  try {
    const res = await api('/api/proposals/reject', { method: 'POST', body: JSON.stringify({ proposal_key: key, category }) });
    showMsg(res.summary);
    await loadAnalysis();
    if (document.getElementById('tab-proposals').style.display !== 'none') await loadProposals(PROP_PAGE);
  } catch (e) { showMsg(e.message, true); }
}

function openEntityFromAny(eid) {
  const btn = document.querySelectorAll('.tab')[5];
  showTab('inspector', btn);
  loadEntityDetail(eid);
}

async function searchEntities() {
  try {
    const q = document.getElementById('ent-search').value;
    const rows = await api('/api/entities?q=' + encodeURIComponent(q) + '&limit=40');
    document.getElementById('ent-list').innerHTML = `<table><tr><th>ID</th><th>Name</th><th>Known</th><th>Action</th></tr>
      ${rows.map(r => `<tr><td>${esc(r.id)}</td><td class="rtl">${esc(r.name)}<br><span class="muted">${esc(r.description)}</span></td><td>${esc(r.known_count)}</td>
      <td><button class="btn btn-blue" onclick="loadEntityDetail(${r.id})">Inspect & Edit</button></td></tr>`).join('')}</table>`;
  } catch (e) { showMsg(e.message, true); }
}

async function loadEntityDetail(eid, filter = CURRENT_ENTITY_FILTER, qSearch = '') {
  try {
    CURRENT_ENTITY_ID = eid;
    CURRENT_ENTITY_FILTER = filter;
    const d = await api(`/api/entities/${eid}?filter_state=${encodeURIComponent(filter)}&q=${encodeURIComponent(qSearch)}`);
    const e = d.entity;
    const typeLabel = e.is_real_person === true ? 'Real Person' : (e.is_real_person === false ? 'Fictional' : 'Unknown Domain');
    const box = document.getElementById('ent-detail');
    box.style.display = 'block';
    box.innerHTML = `<div class="row" style="justify-content:space-between">
        <h3 style="margin:0" class="rtl">[${esc(e.id)}] ${esc(e.name)}</h3>
        <span class="badge b-info">${esc(typeLabel)} • ${esc(e.known_count)}/${esc(e.total_questions)} known (${esc(e.coverage_pct)}%)</span>
      </div>
      <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, e.coverage_pct)}%"></div></div>
      ${e.inconsistent_flags && e.inconsistent_flags.length ? `<div class="banner show warn">${e.inconsistent_flags.map(f => esc(f.summary)).join(' | ')}</div>` : ''}
      <div class="row" style="margin-bottom:12px">
        <input id="edit-ent-name" type="text" value="${esc(e.name)}" style="min-width:220px;flex:1" />
        <input id="edit-ent-desc" type="text" value="${esc(e.description)}" style="min-width:220px;flex:1" />
        <button class="btn btn-ok" onclick="saveEntityMeta(${e.id})">Save Metadata</button>
      </div>
      <div class="row" style="margin-bottom:12px">
        <input id="ent-q-search" type="text" value="${esc(qSearch)}" placeholder="Filter questions by text or Q#..." style="flex:1;min-width:200px" onkeydown="if(event.key==='Enter') loadEntityDetail(${e.id},'${esc(filter)}',this.value)" />
        <button class="btn btn-blue" onclick="loadEntityDetail(${e.id},'${esc(filter)}',document.getElementById('ent-q-search').value)">Filter Qs</button>
        <button class="btn" onclick="loadEntityDetail(${e.id},'known',document.getElementById('ent-q-search').value)">Known (${esc(e.known_count)})</button>
        <button class="btn" onclick="loadEntityDetail(${e.id},'unknown',document.getElementById('ent-q-search').value)">Unknown (${esc(e.unknown_count)})</button>
        <button class="btn" onclick="loadEntityDetail(${e.id},'all',document.getElementById('ent-q-search').value)">All (${esc(e.total_questions)})</button>
      </div>
      <div class="table-wrap"><table><tr><th>Q#</th><th>Question</th><th>State / Weight</th><th>Edit</th></tr>
        ${d.questions.slice(0, 150).map(q => `<tr>
          <td>Q${esc(q.question_id)}</td>
          <td class="rtl">${esc(q.question_text)}</td>
          <td><code>${esc(q.state)}: ${esc(q.weight)}</code></td>
          <td>
            <select onchange="saveEntityWeight(${e.id},${q.question_id},this.value)">
              <option value="1.0" ${q.state==='known'&&q.weight===1?'selected':''}>1.0 (Yes)</option>
              <option value="0.75" ${q.state==='known'&&q.weight===0.75?'selected':''}>0.75 (Prob Yes)</option>
              <option value="unknown" ${q.state!=='known'?'selected':''}>0.5 (Unknown)</option>
              <option value="0.25" ${q.state==='known'&&q.weight===0.25?'selected':''}>0.25 (Prob No)</option>
              <option value="0.0" ${q.state==='known'&&q.weight===0?'selected':''}>0.0 (No)</option>
            </select>
          </td>
        </tr>`).join('')}
      </table></div>`;
  } catch (e) { showMsg(e.message, true); }
}

async function saveEntityMeta(eid) {
  try {
    const name = document.getElementById('edit-ent-name').value;
    const description = document.getElementById('edit-ent-desc').value;
    const res = await api(`/api/entities/${eid}/metadata`, { method: 'POST', body: JSON.stringify({ name, description }) });
    showMsg(res.summary);
    await loadAnalysis();
    await loadEntityDetail(eid, CURRENT_ENTITY_FILTER);
  } catch (e) { showMsg(e.message, true); }
}

async function saveEntityWeight(eid, qid, val) {
  try {
    const body = val === 'unknown' ? { question_id: qid, weight: 0.5, state: 'unknown' } : { question_id: qid, weight: Number(val), state: 'known' };
    const res = await api(`/api/entities/${eid}/weight`, { method: 'POST', body: JSON.stringify(body) });
    showMsg(res.summary);
    await loadAnalysis();
  } catch (e) { showMsg(e.message, true); }
}

function renderBenchmark(bm) {
  const el = document.getElementById('benchmark-result');
  if (!bm) {
    el.innerHTML = '<p class="muted">No benchmark recorded yet for this workspace.</p>';
    return;
  }
  const s = bm.source;
  const w = bm.working;
  const d = bm.deltas;
  const alertHtml = bm.regressions.length
    ? `<div class="banner show err">Regressions Detected: ${bm.regressions.map(esc).join(' | ')}</div>`
    : `<div class="banner show ok">No regressions detected across ${esc(bm.trials)} sampled shared entities (seed=${esc(bm.seed)}).</div>`;
  const staleHtml = bm.is_stale
    ? `<div class="banner show warn">Stale result: working copy changed after this benchmark was run (at rev #${esc(bm.working_rev)}).</div>`
    : '';
  el.innerHTML = staleHtml + alertHtml + `<div class="table-wrap"><table>
    <tr><th>Metric</th><th>Source DB (Original)</th><th>Working Copy</th><th>Delta (Working - Source)</th></tr>
    <tr><td>Overall Top-1 Accuracy</td><td>${esc(s.top1_pct)}%</td><td>${esc(w.top1_pct)}%</td><td><strong>${d.top1_pct >= 0 ? '+' : ''}${esc(d.top1_pct)} pp</strong></td></tr>
    <tr><td>Overall Top-3 Accuracy</td><td>${esc(s.top3_pct)}%</td><td>${esc(w.top3_pct)}%</td><td><strong>${d.top3_pct >= 0 ? '+' : ''}${esc(d.top3_pct)} pp</strong></td></tr>
    <tr><td>Average Questions</td><td>${esc(s.avg_questions)}</td><td>${esc(w.avg_questions)}</td><td><strong>${d.avg_questions >= 0 ? '+' : ''}${esc(d.avg_questions)}</strong></td></tr>
    <tr><td>Real Persons Top-1 / Avg Q (n=${esc(s.by_category.real.n)})</td><td>${esc(s.by_category.real.top1_pct)}% / ${esc(s.by_category.real.avg_questions)} Q</td><td>${esc(w.by_category.real.top1_pct)}% / ${esc(w.by_category.real.avg_questions)} Q</td><td><strong>${d.real_top1_pct >= 0 ? '+' : ''}${esc(d.real_top1_pct)} pp / ${d.real_avg_questions >= 0 ? '+' : ''}${esc(d.real_avg_questions)} Q</strong></td></tr>
    <tr><td>Fictional Top-1 / Avg Q (n=${esc(s.by_category.fictional.n)})</td><td>${esc(s.by_category.fictional.top1_pct)}% / ${esc(s.by_category.fictional.avg_questions)} Q</td><td>${esc(w.by_category.fictional.top1_pct)}% / ${esc(w.by_category.fictional.avg_questions)} Q</td><td>—</td></tr>
    <tr><td>Early Wrong Stops</td><td>${esc(s.early_wrong_stops)}</td><td>${esc(w.early_wrong_stops)}</td><td><strong>${d.early_wrong_stops >= 0 ? '+' : ''}${esc(d.early_wrong_stops)}</strong></td></tr>
  </table></div>`;
}

async function loadLastBenchmark() {
  try {
    const bm = await api('/api/benchmark');
    renderBenchmark(bm);
  } catch (e) { showMsg(e.message, true); }
}

async function runBenchmark() {
  const btn = document.getElementById('bm-run-btn');
  btn.disabled = true;
  try {
    const trials = Number(document.getElementById('bm-trials').value || 50);
    const seed = Number(document.getElementById('bm-seed').value || 42);
    const bm = await api('/api/benchmark', { method: 'POST', body: JSON.stringify({ trials, seed }) });
    renderBenchmark(bm);
    await loadAnalysis();
    showMsg('Benchmark comparison completed.');
  } catch (e) {
    showMsg(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function loadHistory() {
  try {
    const rows = await api('/api/history');
    document.getElementById('history-table').innerHTML = `<table>
      <tr><th>Rev</th><th>Action</th><th>Summary</th><th>Timestamp</th><th>Rollback</th></tr>
      ${rows.map(r => `<tr>
        <td>#${esc(r.revision_id)}</td>
        <td><code>${esc(r.action)}</code> ${r.rolled_back ? '<span class="badge b-rejected">rolled back</span>' : ''}</td>
        <td class="rtl">${esc(r.summary)}</td>
        <td>${esc(r.timestamp)}</td>
        <td>${r.snapshot_before && r.revision_id > 0 && !r.rolled_back ? `<button class="btn btn-warn" onclick="rollback(${r.revision_id})">Rollback before #${r.revision_id}</button>` : ''}</td>
      </tr>`).join('')}
    </table>`;
  } catch (e) { showMsg(e.message, true); }
}

async function rollback(revId) {
  try {
    const res = await api('/api/rollback', { method: 'POST', body: JSON.stringify({ revision_id: revId }) });
    showMsg(res.summary);
    await loadAnalysis();
    await loadHistory();
  } catch (e) { showMsg(e.message, true); }
}

async function exportApproved() {
  try {
    const output_path = document.getElementById('export-path').value.trim() || null;
    const res = await api('/api/export', { method: 'POST', body: JSON.stringify({ output_path }) });
    document.getElementById('export-result').innerHTML =
      `Exported: <code>${esc(res.output_path)}</code> (SHA256: <code>${esc(res.sha256)}</code>, entities=${esc(res.validation.entities)}, questions=${esc(res.validation.questions)}, FK violations=${esc(res.validation.foreign_key_violations)})`;
    showMsg('Validated and exported approved database successfully.');
    await loadAnalysis();
  } catch (e) { showMsg(e.message, true); }
}

async function resetWorkspace() {
  try {
    await api('/api/workspace/reset', { method: 'POST' });
    showMsg('Working copy reset from read-only source database.');
    await loadAnalysis();
  } catch (e) { showMsg(e.message, true); }
}

loadAnalysis().catch(e => showMsg(e.message, true));
</script>
</body>
</html>
"""


def create_studio_app(workspace: KnowledgeStudioWorkspace) -> FastAPI:
    """Create the localhost-only Knowledge Studio FastAPI app."""
    app = FastAPI(title="Akinator Knowledge Studio (Local Only)", version="0.2.0")
    app.state.workspace = workspace

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(_STUDIO_HTML)

    @app.get("/api/analysis")
    def get_analysis():
        return workspace.get_analysis()

    @app.get("/api/proposals")
    def list_proposals(
        category: str = Query(default="all"),
        priority: str = Query(default="all"),
        status: str = Query(default="all"),
        min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
        q: str = Query(default=""),
        sort_by: str = Query(default="priority"),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=1, le=100),
    ):
        return workspace.query_proposals(
            category=category,
            priority=priority,
            status=status,
            min_confidence=min_confidence,
            q=q,
            sort_by=sort_by,
            page=page,
            page_size=page_size,
        )

    @app.get("/api/entities/merge-preview")
    def preview_entity_merge(keep_id: int = Query(...), merge_id: int = Query(...)):
        try:
            return workspace.preview_entity_merge(keep_id, merge_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/entities/merge")
    def apply_entity_merge(payload: EntityMergeRequest):
        try:
            return workspace.apply_entity_merge(
                payload.keep_id, payload.merge_id, proposal_key=payload.proposal_key
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/questions/merge-preview")
    def preview_question_merge(keep_id: int = Query(...), retire_id: int = Query(...)):
        try:
            return workspace.preview_question_merge(keep_id, retire_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/questions/merge")
    def apply_question_merge(payload: QuestionMergeRequest):
        try:
            return workspace.apply_question_merge(
                payload.keep_id, payload.retire_id, proposal_key=payload.proposal_key
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/proposals/reject")
    def reject_proposal(payload: RejectProposalRequest):
        try:
            return workspace.reject_proposal(payload.proposal_key, payload.category, payload.note)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/proposals/unreject")
    def unreject_proposal(payload: UnrejectProposalRequest):
        return workspace.unreject_proposal(payload.proposal_key)

    @app.get("/api/entities")
    def list_entities(q: str = Query(default=""), limit: int = Query(default=50, ge=1, le=500)):
        return workspace.list_entities(q, limit=limit)

    @app.get("/api/entities/{entity_id}")
    def get_entity(
        entity_id: int,
        filter_state: str = Query(default="all"),
        q: str = Query(default=""),
    ):
        try:
            return workspace.get_entity_detail(entity_id, filter_state=filter_state, query=q)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/entities/{entity_id}/metadata")
    def update_metadata(entity_id: int, payload: EntityMetadataRequest):
        try:
            return workspace.update_entity_metadata(entity_id, payload.name, payload.description)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/entities/{entity_id}/weight")
    def update_weight(entity_id: int, payload: WeightUpdateRequest):
        try:
            return workspace.set_entity_weight(
                entity_id,
                payload.question_id,
                payload.weight,
                payload.state,
                proposal_key=payload.proposal_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/benchmark")
    def get_benchmark():
        return workspace.get_last_benchmark()

    @app.post("/api/benchmark")
    def run_benchmark(payload: BenchmarkRequest):
        try:
            return workspace.run_benchmark(trials=payload.trials, seed=payload.seed)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/history")
    def get_history():
        return workspace.get_history()

    @app.post("/api/rollback")
    def rollback(payload: RollbackRequest):
        try:
            return workspace.rollback_to_revision(payload.revision_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/export")
    def export_db(payload: ExportRequest):
        try:
            return workspace.export_approved_db(payload.output_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/workspace/reset")
    def reset_workspace():
        return workspace.reset_workspace()

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch local Akinator Knowledge Studio.")
    parser.add_argument("--source", default=kb_optimizer.DEFAULT_DB_PATH, help="Read-only source SQLite DB path.")
    parser.add_argument("--workspace", default=DEFAULT_WORKSPACE_DIR, help="Isolated working directory.")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (localhost/127.0.0.1 only).")
    parser.add_argument("--port", type=int, default=8765, help="Local port.")
    args = parser.parse_args(argv)

    if args.host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback host {args.host!r}: Akinator Knowledge Studio is strictly local-only."
        )

    workspace = KnowledgeStudioWorkspace(args.source, args.workspace)
    app = create_studio_app(workspace)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
