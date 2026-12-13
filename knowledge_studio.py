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
from pydantic import BaseModel, ConfigDict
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
  header { padding: 14px 20px; background: var(--panel); border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }
  .title { font-size: 1.15rem; font-weight: 800; color: var(--gold); }
  .layer-pill { font-size: 0.78rem; padding: 4px 10px; border-radius: 999px; background: var(--panel-2); border: 1px solid var(--border); color: var(--muted); }
  .nav { display: flex; flex-wrap: wrap; gap: 6px; padding: 12px 20px; background: #0f1629; border-bottom: 1px solid var(--border); }
  .tab { background: var(--panel-2); color: var(--muted); border: 1px solid var(--border); padding: 8px 14px; border-radius: 10px; cursor: pointer; font-weight: 600; }
  .tab.active { background: rgba(245, 158, 11, 0.16); border-color: var(--gold); color: var(--gold); }
  main { max-width: 1200px; margin: 0 auto; padding: 18px 20px 48px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 16px; margin-bottom: 16px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px; margin-bottom: 16px; }
  .stat { background: var(--panel-2); border: 1px solid var(--border); border-radius: 12px; padding: 12px; }
  .stat-val { font-size: 1.35rem; font-weight: 800; color: var(--gold); }
  .stat-lbl { font-size: 0.8rem; color: var(--muted); }
  table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
  th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
  th { color: var(--muted); font-weight: 700; }
  .rtl { direction: rtl; unicode-bidi: plaintext; }
  .btn { padding: 6px 11px; border-radius: 8px; border: 1px solid var(--border); background: var(--panel-2); color: var(--text); cursor: pointer; font-weight: 600; font-size: 0.82rem; }
  .btn:hover { opacity: 0.9; }
  .btn-ok { background: rgba(16, 185, 129, 0.2); border-color: var(--green); color: #6ee7b7; }
  .btn-bad { background: rgba(239, 68, 68, 0.2); border-color: var(--red); color: #fca5a5; }
  .btn-warn { background: rgba(245, 158, 11, 0.2); border-color: var(--gold); color: #fcd34d; }
  .btn-blue { background: rgba(59, 130, 246, 0.2); border-color: var(--blue); color: #93c5fd; }
  .badge { font-size: 0.74rem; padding: 2px 8px; border-radius: 999px; font-weight: 700; border: 1px solid var(--border); }
  .b-pending { color: #fcd34d; background: rgba(245, 158, 11, 0.14); }
  .b-approved { color: #6ee7b7; background: rgba(16, 185, 129, 0.14); }
  .b-rejected { color: #fca5a5; background: rgba(239, 68, 68, 0.14); }
  .banner { padding: 10px 14px; border-radius: 10px; margin-bottom: 14px; font-size: 0.9rem; display: none; }
  .banner.show { display: block; }
  .banner.ok { background: rgba(16, 185, 129, 0.16); border: 1px solid var(--green); color: #a7f3d0; }
  .banner.err { background: rgba(239, 68, 68, 0.16); border: 1px solid var(--red); color: #fecaca; }
  input, select { background: #0d1324; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 7px 10px; font-size: 0.88rem; }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .muted { color: var(--muted); }
</style>
</head>
<body>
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
  <button class="tab" onclick="showTab('dup-entities', this)">Duplicate Entities</button>
  <button class="tab" onclick="showTab('dup-questions', this)">Similar Questions</button>
  <button class="tab" onclick="showTab('gaps', this)">Gaps & Weights</button>
  <button class="tab" onclick="showTab('inspector', this)">Entity Inspector</button>
  <button class="tab" onclick="showTab('history', this)">History & Rollback</button>
</div>

<main>
  <div id="banner" class="banner"></div>

  <section id="tab-dashboard" class="tab-panel">
    <div class="grid" id="dash-stats"></div>
    <div class="card">
      <h3 style="margin-top:0">Three-Layer Workflow & Export</h3>
      <p class="muted" id="layer-paths"></p>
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

  <section id="tab-dup-entities" class="tab-panel" style="display:none">
    <div id="merge-preview-box" class="card" style="display:none"></div>
    <div class="card">
      <h3 style="margin-top:0">Duplicate Entity Proposals</h3>
      <div id="dup-entities-table"></div>
    </div>
  </section>

  <section id="tab-dup-questions" class="tab-panel" style="display:none">
    <div id="q-preview-box" class="card" style="display:none"></div>
    <div class="card">
      <h3 style="margin-top:0">Similar / Near-Duplicate Questions</h3>
      <div id="dup-questions-table"></div>
    </div>
  </section>

  <section id="tab-gaps" class="tab-panel" style="display:none">
    <div class="card">
      <h3 style="margin-top:0">Non-Discrete Weight Normalizations (Manual Approve / Reject)</h3>
      <div id="weight-norms-table"></div>
    </div>
    <div class="card">
      <h3 style="margin-top:0">Poor-Coverage Questions & Sparse Entities</h3>
      <div id="gaps-content"></div>
    </div>
  </section>

  <section id="tab-inspector" class="tab-panel" style="display:none">
    <div class="card">
      <div class="row">
        <input id="ent-search" type="text" placeholder="Search entity name/description..." style="flex:1;min-width:220px" />
        <button class="btn btn-blue" onclick="searchEntities()">Search</button>
      </div>
      <div id="ent-list" style="margin-top:12px"></div>
    </div>
    <div id="ent-detail" class="card" style="display:none"></div>
  </section>

  <section id="tab-history" class="tab-panel" style="display:none">
    <div class="card">
      <h3 style="margin-top:0">Working Copy Change History & Rollback</h3>
      <div id="history-table"></div>
    </div>
  </section>
</main>

<script>
let ANALYSIS = null;
let CURRENT_ENTITY_ID = null;

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function showMsg(text, isErr = false) {
  const el = document.getElementById('banner');
  el.textContent = text;
  el.className = 'banner show ' + (isErr ? 'err' : 'ok');
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
  return data;
}

function showTab(name, btn) {
  document.querySelectorAll('.tab-panel').forEach(p => p.style.display = 'none');
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).style.display = 'block';
  btn.classList.add('active');
  if (name === 'inspector' && !document.getElementById('ent-list').innerHTML) searchEntities();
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

  document.getElementById('dash-stats').innerHTML = [
    ['Entities', ov.entities],
    ['Real Persons', ov.real_person_entities],
    ['Questions', ov.questions],
    ['Known Weights', ov.weight_states.known || 0],
    ['Avg Known / Entity', ov.avg_known_per_entity],
    ['Avg Known / Real', ov.avg_known_per_real_entity],
    ['Dup Entities', ANALYSIS.duplicate_entities.length],
    ['Approved / Rejected', `${st.approved_count} / ${st.rejected_count}`],
  ].map(([lbl, val]) => `<div class="stat"><div class="stat-val">${esc(val)}</div><div class="stat-lbl">${esc(lbl)}</div></div>`).join('');

  renderClusters();
  renderDupEntities();
  renderDupQuestions();
  renderGaps();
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
    <tr><th>Status</th><th>Keep</th><th>Merge</th><th>Stats</th><th>Reason</th><th>Actions</th></tr>
    ${rows.map(p => `<tr>
      <td>${statusBadge(p.review_status)}</td>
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
    const box = document.getElementById('merge-preview-box');
    box.style.display = 'block';
    box.innerHTML = `<h3 style="margin-top:0">Merge Preview: [${keepId}] ← [${mergeId}]</h3>
      <p class="rtl"><strong>Keep:</strong> ${esc(pv.keep_entity.name)} (${esc(pv.keep_entity.description)})<br>
      <strong>Merge & Delete:</strong> ${esc(pv.merge_entity.name)} (${esc(pv.merge_entity.description)})</p>
      <p>Transferable weights: <strong>${esc(pv.stats.transferable_count)}</strong> | Conflicts: <strong>${esc(pv.stats.conflict_count)}</strong> | Agreeing: <strong>${esc(pv.stats.agreeing_known)}</strong></p>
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
    <tr><th>Status</th><th>Keep</th><th>Retire</th><th>Stats</th><th>Actions</th></tr>
    ${rows.slice(0, 40).map(p => `<tr>
      <td>${statusBadge(p.review_status)}</td>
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
    const box = document.getElementById('q-preview-box');
    box.style.display = 'block';
    box.innerHTML = `<h3 style="margin-top:0">Question Merge Preview: Q${keepId} ← Q${retireId}</h3>
      <p class="rtl"><strong>Keep:</strong> ${esc(pv.keep_question.text)}<br><strong>Retire:</strong> ${esc(pv.retire_question.text)}</p>
      <p>Transferable weights: <strong>${esc(pv.stats.transferable_count)}</strong> | Conflicts: <strong>${esc(pv.stats.conflict_count)}</strong></p>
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
        <button class="btn btn-bad" onclick="rejectProposal('${esc(n.proposal_key)}','weight_norm')">Reject</button>` : ''}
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
  } catch (e) { showMsg(e.message, true); }
}

async function rejectProposal(key, category) {
  try {
    const res = await api('/api/proposals/reject', { method: 'POST', body: JSON.stringify({ proposal_key: key, category }) });
    showMsg(res.summary);
    await loadAnalysis();
  } catch (e) { showMsg(e.message, true); }
}

function openEntityFromAny(eid) {
  const btn = document.querySelectorAll('.tab')[4];
  showTab('inspector', btn);
  loadEntityDetail(eid);
}

async function searchEntities() {
  try {
    const q = document.getElementById('ent-search').value;
    const rows = await api('/api/entities?q=' + encodeURIComponent(q) + '&limit=30');
    document.getElementById('ent-list').innerHTML = `<table><tr><th>ID</th><th>Name</th><th>Known</th><th>Action</th></tr>
      ${rows.map(r => `<tr><td>${esc(r.id)}</td><td class="rtl">${esc(r.name)}<br><span class="muted">${esc(r.description)}</span></td><td>${esc(r.known_count)}</td>
      <td><button class="btn btn-blue" onclick="loadEntityDetail(${r.id})">Edit</button></td></tr>`).join('')}</table>`;
  } catch (e) { showMsg(e.message, true); }
}

async function loadEntityDetail(eid, filter = 'all') {
  try {
    CURRENT_ENTITY_ID = eid;
    const d = await api(`/api/entities/${eid}?filter_state=${encodeURIComponent(filter)}`);
    const e = d.entity;
    const box = document.getElementById('ent-detail');
    box.style.display = 'block';
    box.innerHTML = `<h3 style="margin-top:0" class="rtl">[${esc(e.id)}] ${esc(e.name)} (${esc(e.known_count)} known)</h3>
      <div class="row" style="margin-bottom:12px">
        <input id="edit-ent-name" type="text" value="${esc(e.name)}" style="min-width:240px;flex:1" />
        <input id="edit-ent-desc" type="text" value="${esc(e.description)}" style="min-width:240px;flex:1" />
        <button class="btn btn-ok" onclick="saveEntityMeta(${e.id})">Save Metadata</button>
        <button class="btn" onclick="loadEntityDetail(${e.id},'known')">Known Only</button>
        <button class="btn" onclick="loadEntityDetail(${e.id},'unknown')">Unknown Only</button>
        <button class="btn" onclick="loadEntityDetail(${e.id},'all')">All</button>
      </div>
      <table><tr><th>Q#</th><th>Question</th><th>State / Weight</th><th>Edit</th></tr>
        ${d.questions.slice(0, 120).map(q => `<tr>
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
      </table>`;
  } catch (e) { showMsg(e.message, true); }
}

async function saveEntityMeta(eid) {
  try {
    const name = document.getElementById('edit-ent-name').value;
    const description = document.getElementById('edit-ent-desc').value;
    const res = await api(`/api/entities/${eid}/metadata`, { method: 'POST', body: JSON.stringify({ name, description }) });
    showMsg(res.summary);
    await loadAnalysis();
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
    app = FastAPI(title="Akinator Knowledge Studio (Local Only)", version="0.1.0")
    app.state.workspace = workspace

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(_STUDIO_HTML)

    @app.get("/api/analysis")
    def get_analysis():
        return workspace.get_analysis()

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
    def get_entity(entity_id: int, filter_state: str = Query(default="all")):
        try:
            return workspace.get_entity_detail(entity_id, filter_state=filter_state)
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
