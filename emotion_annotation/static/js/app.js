/* ============================================================
   Emotion Annotation System — Frontend Logic
   ============================================================ */

'use strict';

// ── State ──────────────────────────────────────────────────
const state = {
  files: [],
  activeFileId: null,
  annotations: [],
  emotions: [],
  selectedEmotion: null,
  markStart: null,       // start time while marking
  isMarking: false,
  confidence: 1.0,
  intensity: 'medium',
  annotatorId: localStorage.getItem('annotatorId') || 'annotator1',
};

// ── DOM refs ───────────────────────────────────────────────
const $ = id => document.getElementById(id);

const dom = {
  fileList:        $('file-list'),
  mediaWrapper:    $('media-wrapper'),
  timeline:        $('timeline'),
  timelineProgress:$('timeline-progress'),
  timelineCursor:  $('timeline-cursor'),
  timeStart:       $('time-start'),
  timeEnd:         $('time-end'),
  annList:         $('ann-list'),
  annCount:        $('ann-count'),
  uploadModal:     $('upload-modal'),
  dropZone:        $('drop-zone'),
  fileInput:       $('file-input'),
  uploadProgress:  $('upload-progress'),
  progressBar:     $('progress-bar'),
  btnMark:         $('btn-mark'),
  btnSave:         $('btn-save'),
  btnExport:       $('btn-export'),
  btnExportAll:    $('btn-export-all'),
  confidenceSlider:$('confidence-slider'),
  confidenceVal:   $('confidence-val'),
  notesInput:      $('notes-input'),
  annotatorInput:  $('annotator-input'),
  toastContainer:  $('toast-container'),
  emotionBtns:     document.querySelectorAll('.emotion-btn'),
  intensityBtns:   document.querySelectorAll('.intensity-btn'),
};

let mediaEl = null;  // current <audio> or <video> element

// ── Initialise ────────────────────────────────────────────
async function init() {
  dom.annotatorInput.value = state.annotatorId;
  dom.annotatorInput.addEventListener('input', () => {
    state.annotatorId = dom.annotatorInput.value.trim() || 'annotator1';
    localStorage.setItem('annotatorId', state.annotatorId);
  });

  dom.confidenceSlider.addEventListener('input', () => {
    state.confidence = parseFloat(dom.confidenceSlider.value);
    dom.confidenceVal.textContent = state.confidence.toFixed(2);
  });

  dom.intensityBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      dom.intensityBtns.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      state.intensity = btn.dataset.intensity;
    });
  });

  dom.emotionBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      dom.emotionBtns.forEach(b => b.classList.remove('selected'));
      btn.classList.add('selected');
      state.selectedEmotion = btn.dataset.emotion;
    });
  });

  dom.btnMark.addEventListener('click', handleMark);
  dom.btnSave.addEventListener('click', saveAnnotation);
  dom.btnExport.addEventListener('click', exportCurrent);
  dom.btnExportAll.addEventListener('click', exportAll);

  // Upload modal
  $('btn-upload').addEventListener('click', () => openModal());
  $('modal-close').addEventListener('click', closeModal);
  dom.uploadModal.addEventListener('click', e => { if (e.target === dom.uploadModal) closeModal(); });

  // Drag & drop
  dom.dropZone.addEventListener('click', () => dom.fileInput.click());
  dom.dropZone.addEventListener('dragover', e => { e.preventDefault(); dom.dropZone.classList.add('over'); });
  dom.dropZone.addEventListener('dragleave', () => dom.dropZone.classList.remove('over'));
  dom.dropZone.addEventListener('drop', e => {
    e.preventDefault();
    dom.dropZone.classList.remove('over');
    const files = e.dataTransfer.files;
    if (files.length) uploadFile(files[0]);
  });
  dom.fileInput.addEventListener('change', e => {
    if (e.target.files.length) uploadFile(e.target.files[0]);
  });

  // Timeline click
  dom.timeline.addEventListener('click', onTimelineClick);

  await loadFiles();
  await loadEmotions();
}

// ── Emotion list ──────────────────────────────────────────
async function loadEmotions() {
  try {
    const resp = await fetch('/api/emotions');
    state.emotions = await resp.json();
  } catch (_) { /* use buttons already rendered in HTML */ }
}

// ── File management ───────────────────────────────────────
async function loadFiles() {
  try {
    const resp = await fetch('/api/files');
    state.files = await resp.json();
    renderFileList();
  } catch (e) {
    toast('Failed to load files', 'error');
  }
}

function renderFileList() {
  dom.fileList.innerHTML = '';
  if (!state.files.length) {
    dom.fileList.innerHTML = '<p style="color:var(--text-muted);padding:16px;text-align:center;font-size:13px;">No files uploaded yet</p>';
    return;
  }
  state.files.forEach(f => {
    const el = document.createElement('div');
    el.className = 'file-item' + (f.id === state.activeFileId ? ' active' : '');
    el.innerHTML = `
      <span class="file-icon">${f.media_type === 'audio' ? '🎵' : '🎬'}</span>
      <div class="file-info">
        <div class="file-name" title="${esc(f.original_name)}">${esc(f.original_name)}</div>
        <div class="file-meta">${f.media_type} · ${fmtSize(f.file_size)}</div>
      </div>
      <span class="badge ${f.id === state.activeFileId ? 'active-badge' : ''}">${f.annotation_count}</span>
    `;
    el.addEventListener('click', () => selectFile(f.id));
    dom.fileList.appendChild(el);
  });
}

async function selectFile(fileId) {
  state.activeFileId = fileId;
  state.markStart = null;
  state.isMarking = false;
  dom.btnMark.textContent = '⏺ Start Mark';
  dom.btnMark.classList.remove('btn-primary');
  dom.btnMark.classList.add('btn-ghost');

  const file = state.files.find(f => f.id === fileId);
  if (!file) return;

  renderFileList();
  loadMedia(file);
  await loadAnnotations(fileId);
}

function loadMedia(file) {
  const isVideo = file.media_type === 'video';
  const tag = isVideo ? 'video' : 'audio';
  const mediaUrl = `/media/${file.id}`;

  dom.mediaWrapper.innerHTML = `<${tag} id="media-player" controls preload="metadata" src="${mediaUrl}"></${tag}>`;
  mediaEl = $('media-player');

  mediaEl.addEventListener('loadedmetadata', () => {
    // Report duration to server
    if (mediaEl.duration && isFinite(mediaEl.duration)) {
      fetch(`/api/files/${file.id}/duration?duration=${mediaEl.duration}`, { method: 'PATCH' });
    }
    renderTimeline();
  });

  mediaEl.addEventListener('timeupdate', () => {
    renderTimelineCursor();
  });
}

// ── Annotations ───────────────────────────────────────────
async function loadAnnotations(fileId) {
  try {
    const resp = await fetch(`/api/annotations/${fileId}`);
    state.annotations = await resp.json();
    renderAnnotationList();
    renderTimeline();
  } catch (e) {
    toast('Failed to load annotations', 'error');
  }
}

async function saveAnnotation() {
  if (!state.activeFileId) return toast('Select a file first', 'error');
  if (!state.selectedEmotion) return toast('Select an emotion', 'error');

  const start = parseFloat(dom.timeStart.value);
  const end = parseFloat(dom.timeEnd.value);

  if (isNaN(start) || isNaN(end) || end <= start) {
    return toast('Invalid time range', 'error');
  }

  const body = {
    file_id: state.activeFileId,
    annotator_id: state.annotatorId,
    emotion: state.selectedEmotion,
    start_time: start,
    end_time: end,
    confidence: state.confidence,
    intensity: state.intensity,
    notes: dom.notesInput.value.trim(),
  };

  try {
    const resp = await fetch('/api/annotations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!resp.ok) {
      const err = await resp.json();
      throw new Error(err.detail || 'Save failed');
    }
    const ann = await resp.json();
    state.annotations.push(ann);
    state.annotations.sort((a, b) => a.start_time - b.start_time);
    renderAnnotationList();
    renderTimeline();
    dom.notesInput.value = '';
    dom.timeStart.value = '';
    dom.timeEnd.value = '';
    state.markStart = null;
    state.isMarking = false;
    dom.btnMark.textContent = '⏺ Start Mark';
    dom.btnMark.classList.remove('btn-primary');
    dom.btnMark.classList.add('btn-ghost');

    // Update file badge
    const f = state.files.find(x => x.id === state.activeFileId);
    if (f) f.annotation_count = state.annotations.length;
    renderFileList();
    toast('Annotation saved', 'success');
  } catch (e) {
    toast(e.message, 'error');
  }
}

async function deleteAnnotation(annId) {
  if (!confirm('Delete this annotation?')) return;
  try {
    await fetch(`/api/annotations/${annId}`, { method: 'DELETE' });
    state.annotations = state.annotations.filter(a => a.id !== annId);
    renderAnnotationList();
    renderTimeline();
    const f = state.files.find(x => x.id === state.activeFileId);
    if (f) f.annotation_count = state.annotations.length;
    renderFileList();
    toast('Annotation deleted', 'info');
  } catch (e) {
    toast('Delete failed', 'error');
  }
}

// ── Marking ───────────────────────────────────────────────
function handleMark() {
  if (!mediaEl) return toast('Load a file first', 'error');

  if (!state.isMarking) {
    // Start marking
    state.markStart = mediaEl.currentTime;
    state.isMarking = true;
    dom.timeStart.value = state.markStart.toFixed(3);
    dom.timeEnd.value = '';
    dom.btnMark.textContent = '⏹ Stop Mark';
    dom.btnMark.classList.remove('btn-ghost');
    dom.btnMark.classList.add('btn-primary');
  } else {
    // Stop marking
    const end = mediaEl.currentTime;
    if (end <= state.markStart) {
      toast('End time must be after start time', 'error');
      return;
    }
    dom.timeEnd.value = end.toFixed(3);
    state.isMarking = false;
    dom.btnMark.textContent = '⏺ Start Mark';
    dom.btnMark.classList.remove('btn-primary');
    dom.btnMark.classList.add('btn-ghost');
  }
}

function onTimelineClick(e) {
  if (!mediaEl || !mediaEl.duration) return;
  const rect = dom.timeline.getBoundingClientRect();
  const ratio = (e.clientX - rect.left) / rect.width;
  const time = ratio * mediaEl.duration;
  mediaEl.currentTime = Math.max(0, Math.min(time, mediaEl.duration));
}

// ── Render ────────────────────────────────────────────────
function renderAnnotationList() {
  dom.annCount.textContent = state.annotations.length;
  dom.annList.innerHTML = '';

  if (!state.annotations.length) {
    dom.annList.innerHTML = '<p style="color:var(--text-muted);font-size:13px;padding:8px 0">No annotations yet.</p>';
    return;
  }

  state.annotations.forEach(ann => {
    const emotion = state.emotions.find(e => e.id === ann.emotion);
    const color = emotion ? emotion.color : '#888';
    const icon = emotion ? emotion.icon : '❓';

    const el = document.createElement('div');
    el.className = 'ann-item';
    el.style.borderLeftColor = color;
    el.innerHTML = `
      <span class="ann-time">${fmtTime(ann.start_time)} → ${fmtTime(ann.end_time)}</span>
      <span class="ann-emotion" style="color:${color}">${icon} ${ann.emotion_label}</span>
      <span class="ann-notes">${esc(ann.notes)}</span>
      <span class="badge" style="font-size:10px">${(ann.confidence * 100).toFixed(0)}%</span>
      <div class="ann-actions">
        <button class="btn btn-ghost btn-sm" onclick="seekTo(${ann.start_time})" title="Seek">▶</button>
        <button class="btn btn-danger btn-sm" onclick="deleteAnnotation('${ann.id}')" title="Delete">✕</button>
      </div>
    `;
    el.addEventListener('click', e => {
      if (!e.target.closest('button')) seekTo(ann.start_time);
    });
    dom.annList.appendChild(el);
  });
}

function renderTimeline() {
  // Clear old segments (keep progress + cursor)
  dom.timeline.querySelectorAll('.timeline-segment').forEach(el => el.remove());

  if (!mediaEl || !mediaEl.duration || !isFinite(mediaEl.duration)) return;

  const dur = mediaEl.duration;
  state.annotations.forEach(ann => {
    const emotion = state.emotions.find(e => e.id === ann.emotion);
    const color = emotion ? emotion.color : '#888';
    const leftPct = (ann.start_time / dur) * 100;
    const widthPct = ((ann.end_time - ann.start_time) / dur) * 100;

    const seg = document.createElement('div');
    seg.className = 'timeline-segment';
    seg.style.left = `${leftPct}%`;
    seg.style.width = `${Math.max(widthPct, 0.3)}%`;
    seg.style.background = color;
    seg.title = `${ann.emotion_label} (${fmtTime(ann.start_time)} – ${fmtTime(ann.end_time)})`;
    seg.addEventListener('click', e => { e.stopPropagation(); seekTo(ann.start_time); });
    dom.timeline.appendChild(seg);
  });

  // Time labels
  const labels = dom.timeline.parentElement.querySelector('.time-labels');
  if (labels) {
    labels.querySelector('.t-start').textContent = '0:00';
    labels.querySelector('.t-end').textContent = fmtTime(dur);
  }
}

function renderTimelineCursor() {
  if (!mediaEl || !mediaEl.duration) return;
  const pct = (mediaEl.currentTime / mediaEl.duration) * 100;
  dom.timelineCursor.style.left = `${pct}%`;
  dom.timelineProgress.style.width = `${pct}%`;
}

// ── Upload ────────────────────────────────────────────────
async function uploadFile(file) {
  dom.uploadProgress.classList.add('show');
  dom.progressBar.style.width = '0%';

  const formData = new FormData();
  formData.append('file', file);

  try {
    // Simulate progress with XMLHttpRequest for actual upload tracking
    await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/files/upload');
      xhr.upload.onprogress = e => {
        if (e.lengthComputable) {
          dom.progressBar.style.width = `${(e.loaded / e.total) * 100}%`;
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve(JSON.parse(xhr.responseText));
        else reject(new Error(JSON.parse(xhr.responseText).detail || 'Upload failed'));
      };
      xhr.onerror = () => reject(new Error('Network error'));
      xhr.send(formData);
    });

    dom.progressBar.style.width = '100%';
    toast(`Uploaded: ${file.name}`, 'success');
    closeModal();
    await loadFiles();
  } catch (e) {
    toast(e.message, 'error');
  } finally {
    setTimeout(() => {
      dom.uploadProgress.classList.remove('show');
      dom.progressBar.style.width = '0%';
    }, 1000);
  }
}

// ── Export ────────────────────────────────────────────────
function exportCurrent() {
  if (!state.activeFileId) return toast('Select a file first', 'error');
  window.open(`/api/export/${state.activeFileId}`, '_blank');
}

function exportAll() {
  window.open('/api/export', '_blank');
}

// ── Modal ─────────────────────────────────────────────────
function openModal() {
  dom.uploadModal.classList.add('open');
}
function closeModal() {
  dom.uploadModal.classList.remove('open');
  dom.fileInput.value = '';
}

// ── Utilities ─────────────────────────────────────────────
function seekTo(time) {
  if (mediaEl) {
    mediaEl.currentTime = time;
    mediaEl.play().catch(() => {});
  }
}

function fmtTime(sec) {
  if (!isFinite(sec)) return '?:??';
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(1).padStart(4, '0');
  return `${m}:${s}`;
}

function fmtSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

function esc(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function toast(msg, type = 'info') {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  dom.toastContainer.appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

// ── Expose globals needed by inline onclick ────────────────
window.deleteAnnotation = deleteAnnotation;
window.seekTo = seekTo;

// ── Boot ──────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', init);
