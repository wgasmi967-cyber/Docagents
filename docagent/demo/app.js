/* Same-origin UI. Provider credentials never enter this application. */
'use strict';
(() => {
  const API = '/api/docagent/v1';
  const $ = (id) => document.getElementById(id);
  const state = { token: '', doc: null, original: '', conversation: null, proposals: [], output: null,
    findings: [], claims: [], coverage: {}, warnings: [], selected: new Set(), busy: false, pending: null, submission: null };
  const labels = { queued: 'En attente du worker…', starting: 'Démarrage du traitement…', indexing: 'Indexation du document…',
    route: 'Lecture de votre demande…', analyzer: 'Analyse du contenu et de sa cohérence…', researcher: 'Recherche de preuves…',
    verifier: 'Vérification des affirmations…', editor: 'Préparation du résultat…', answer_question: 'Préparation de la réponse…',
    validate: 'Validation des références…', completed: 'Traitement terminé.', retry_wait: 'Nouvelle tentative du service…' };
  const verdicts = { supported: 'Étayée', contradicted: 'Contredite', conflicting_evidence: 'Preuves contradictoires',
    insufficient_evidence: 'Preuves insuffisantes', not_applicable: 'Non applicable' };
  const HIGGS = `La découverte du boson de Higgs

Les expériences ATLAS et CMS était responsables de l’annonce de la découverte d’une nouvelle particule le 4 juillet 2015.

La découverte a été annoncée le 4 juillet 2012 au CERN.

En mars 2013, des analyses supplémentaires ont confirmé que la particule était un type de boson de Higgs.

Cette découverte a immédiatement résolu tous les problèmes restants de la physique des particules.

Cette découverte était très importante et a eu un impact très important sur la science.

Contexte historique et impact humain : à préciser.`;

  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = String(text);
    if (className) element.className = className;
    return element;
  }
  function status(message) { $('progress').textContent = message; }
  function view(name) {
    document.querySelectorAll('[data-page]').forEach((page) => { page.hidden = page.dataset.page !== name; });
    document.querySelectorAll('[data-view]').forEach((button) => button.setAttribute('aria-pressed', String(button.dataset.view === name)));
  }
  function httpUrl(value) {
    try { const url = new URL(value); return ['http:', 'https:'].includes(url.protocol) ? url.href : null; }
    catch { return null; }
  }
  function controls() {
    document.body.classList.toggle('busy', state.busy);
    document.querySelectorAll('[data-action], #send-message, #message, #external-check').forEach((element) => { element.disabled = state.busy; });
    ['document-title', 'raw-text', 'content-kind', 'document-file'].forEach((id) => { $(id).disabled = state.busy || Boolean(state.doc); });
    $('approve-output').disabled = state.busy || !state.output || state.output.status !== 'draft' || state.output.revision_id !== state.doc?.current_revision_id;
    const exportingOutput = $('export-target').value === 'output';
    document.querySelectorAll('[data-action^="export-"]').forEach((button) => {
      button.disabled = state.busy || !state.doc || (exportingOutput && (!state.output || state.output.status !== 'approved'));
    });
    $('resume').hidden = !state.pending && (!state.doc || state.doc.indexing_state !== 'pending');
  }
  async function request(path, method = 'GET', body, idempotency = false) {
    let response;
    if (idempotency) {
      const signature = path + JSON.stringify(body);
      if (state.submission?.signature !== signature) state.submission = { signature, key: crypto.randomUUID() };
    }
    try {
      response = await fetch(API + path, {
        method, signal: AbortSignal.timeout(20000),
        headers: { ...(state.token ? { Authorization: 'Bearer ' + state.token } : {}),
          ...(body !== undefined && !(body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}),
          ...(idempotency ? { 'Idempotency-Key': state.submission.key } : {}) },
        body: body instanceof FormData ? body : body === undefined ? undefined : JSON.stringify(body),
      });
    } catch { throw new Error('API inaccessible ou délai dépassé. Vérifiez le serveur et ses journaux.'); }
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const error = new Error(response.status === 401 ? 'Session absente ou expirée. Utilisez « Nouvelle session » et importez à nouveau le document.'
        : data?.error?.message || `Erreur HTTP ${response.status}`);
      error.code = data?.error?.code;
      if (data?.error?.fields) error.message += '\n' + data.error.fields.map((field) => field.location.join('.')).join(', ');
      throw error;
    }
    if (idempotency) state.submission = null;
    return data;
  }
  async function session() {
    if (!state.token) state.token = (await request('/sessions', 'POST')).token;
  }
  async function waitIndexed() {
    const deadline = Date.now() + 360000;
    while (state.doc.indexing_state !== 'ready') {
      if (state.doc.indexing_state === 'failed') throw new Error('Indexation échouée. Vérifiez le worker, le cache E5 et la mémoire disponible. Les détails figurent dans ses journaux.');
      if (Date.now() > deadline) throw new Error('Indexation trop longue. Vérifiez que le worker est lancé puis reprenez le suivi.');
      status('Indexation du document… Le worker doit être lancé.');
      await new Promise((resolve) => setTimeout(resolve, 1500));
      state.doc = await request('/documents/' + state.doc.id);
      renderDocument();
    }
  }
  async function ensureDocument() {
    if (state.doc) { await waitIndexed(); return; }
    const file = $('document-file').files[0];
    let text = $('raw-text').value.trim();
    let binary = file;
    if (file && /\.(txt|md)$/i.test(file.name)) { text = await file.text(); binary = null; }
    if (!binary && !text) throw new Error('Collez du texte, importez un document ou chargez l’exemple.');
    if (file && file.size > 10 * 1024 * 1024) throw new Error('Le fichier dépasse 10 Mo.');
    const scenario = $('content-kind').value === 'scenario';
    if (binary && scenario) throw new Error('Pour conserver le statut de scénario, collez le texte ou importez un fichier TXT/Markdown.');
    await session();
    if (binary) {
      const body = new FormData(); body.append('file', binary);
      state.doc = await request('/documents/uploads', 'POST', body);
    } else {
      state.doc = await request('/documents', 'POST', { title: $('document-title').value.trim() || file?.name || 'Notes du conservateur', text, metadata: { scenario } });
    }
    state.original = state.doc.revision.text;
    state.selected = new Set(state.doc.revision.blocks.map((block) => block.id));
    renderDocument(); controls();
    await waitIndexed();
  }
  function renderDocument() {
    $('document-empty').hidden = Boolean(state.doc);
    $('document-content').hidden = !state.doc;
    if (!state.doc) return;
    $('active-document').textContent = `${state.doc.title}\nRévision ${state.doc.revision.number} · ${state.doc.indexing_state}`;
    $('workspace-heading').textContent = state.doc.title;
    $('revision-label').textContent = 'Révision ' + state.doc.revision.number;
    $('original-text').textContent = state.original;
    $('blocks').replaceChildren();
    state.doc.revision.blocks.forEach((block) => {
      const label = node('label', undefined, 'block');
      const input = node('input'); input.type = 'checkbox'; input.checked = state.selected.has(block.id);
      input.setAttribute('aria-label', 'Sélectionner : ' + block.text.slice(0, 70));
      input.addEventListener('change', () => input.checked ? state.selected.add(block.id) : state.selected.delete(block.id));
      label.append(input, node('span', block.text)); $('blocks').append(label);
    });
  }
  function citations() {
    return [...state.findings.filter((finding) => !finding.stale).flatMap((finding) => finding.detail.citations || []),
      ...(state.output && state.doc && state.output.revision_id === state.doc.current_revision_id ? state.output.citations || [] : [])];
  }
  function renderAnalysis() {
    const count = state.coverage.extracted_factual_claims;
    $('coverage').textContent = count === undefined ? 'Aucune couverture finale disponible. Une absence d’erreur ne prouve pas l’exactitude du document.'
      : `${state.coverage.checked_claims || 0} / ${count} affirmations factuelles extraites ont été vérifiées. Les autres restent non vérifiées.`;
    $('warnings').replaceChildren(...state.warnings.map((warning) => node('p', warning, 'notice')));
    const found = state.findings.filter((finding) => !finding.stale);
    $('findings').replaceChildren();
    found.forEach((finding) => {
      const item = node('article', undefined, 'finding');
      const names = { writing: 'Rédaction', missing_information: 'Information manquante', candidate_contradiction: 'Contradiction à examiner',
        internal_consistency: 'Cohérence', completeness: 'Complétude', verification: 'Vérification' };
      item.append(node('span', names[finding.kind] || finding.kind, 'issue-label'));
      if (finding.detail.quote) item.append(node('p', '« ' + finding.detail.quote + ' »'));
      item.append(node('p', finding.detail.explanation || finding.detail.message || JSON.stringify(finding.detail)));
      $('findings').append(item);
    });
    if (!found.length) $('findings').append(node('p', 'Aucun constat publié. Cela ne signifie pas que tous les faits sont établis.', 'muted'));
    $('claims').replaceChildren();
    state.claims.forEach((claim) => {
      const item = node('article', undefined, 'claim'); item.append(node('p', claim.exact_text));
      if (!claim.assessments.length) item.append(node('p', 'Non vérifiée', 'issue-label'));
      claim.assessments.forEach((assessment) => {
        item.append(node('span', verdicts[assessment.verdict] || assessment.verdict, 'issue-label'), node('p', assessment.explanation));
      });
      $('claims').append(item);
    });
    $('citations').replaceChildren();
    const seen = new Set();
    citations().forEach((citation) => {
      const key = citation.evidence_id || citation.source_id + ':' + citation.quote;
      if (seen.has(key)) return; seen.add(key);
      const item = node('figure', undefined, 'citation');
      item.append(node('blockquote', citation.quote || 'Passage non fourni.'));
      const url = httpUrl(citation.url);
      if (url) { const link = node('a', citation.title || url); link.href = url; link.target = '_blank'; link.rel = 'noopener noreferrer'; item.append(link); }
      else item.append(node('p', citation.title || 'Source documentaire'));
      $('citations').append(item);
    });
    if (!seen.size) $('citations').append(node('p', 'Aucune citation publiée. Les URL seules ne constituent pas des preuves.', 'muted'));
  }
  function renderProposals() {
    const pending = state.proposals.filter((proposal) => proposal.status === 'pending');
    $('proposal-count').textContent = pending.length ? '(' + pending.length + ')' : '';
    $('proposals').replaceChildren();
    pending.forEach((proposal) => {
      const article = node('article', undefined, 'proposal');
      article.append(node('p', proposal.reason), node('p', 'Avant', 'issue-label'), node('del', proposal.original_text), node('p', 'Après', 'issue-label'), node('ins', proposal.replacement));
      const actions = node('div', undefined, 'proposal-actions');
      ['accept', 'reject'].forEach((decision) => {
        const button = node('button', decision === 'accept' ? 'Accepter la modification' : 'Rejeter', decision === 'accept' ? 'primary' : 'quiet');
        button.type = 'button'; button.dataset.action = 'decision';
        button.addEventListener('click', () => perform(() => decide(proposal.id, decision)));
        actions.append(button);
      });
      article.append(actions); $('proposals').append(article);
    });
    if (!pending.length) $('proposals').append(node('p', 'Aucune modification en attente.', 'empty-copy'));
    controls();
  }
  function renderExhibit() {
    $('exhibit-preview').replaceChildren();
    if (!state.output) { $('exhibit-preview').append(node('p', 'Générez une fiche à partir de la version courante.', 'muted')); return; }
    const names = { draft: 'Brouillon · validation humaine requise', approved: 'Fiche approuvée', rejected: 'Fiche rejetée', stale: 'Fiche obsolète · générez une nouvelle version' };
    $('output-status').textContent = names[state.output.status] || state.output.status;
    state.output.content.split(/\n(?=#{1,4} )/).forEach((part) => {
      const lines = part.split('\n');
      if (/^#{1,4} /.test(lines[0])) $('exhibit-preview').append(node('h4', lines.shift().replace(/^#{1,4}\s+/, '')));
      if (lines.length) $('exhibit-preview').append(node('p', lines.join('\n')));
    });
    $('unresolved').replaceChildren(...(state.output.unresolved_issues || []).map((issue) => node('p', typeof issue === 'string' ? issue : JSON.stringify(issue), 'notice')));
    controls();
  }
  async function refresh() {
    if (!state.doc) return;
    state.doc = await request('/documents/' + state.doc.id);
    if (state.output && state.output.revision_id !== state.doc.current_revision_id) state.output.status = 'stale';
    const [found, proposals] = await Promise.all([request('/documents/' + state.doc.id + '/findings'), request('/documents/' + state.doc.id + '/proposals')]);
    state.findings = found.findings; state.claims = found.claims; state.proposals = proposals;
    renderDocument(); renderAnalysis(); renderProposals(); renderExhibit();
  }
  function addMessage(role, text, passages = []) {
    const message = node('li', text, role === 'user' ? 'user-message' : 'assistant-message');
    message.prepend(node('span', role === 'user' ? 'Vous\n' : 'Conservateur\n', 'issue-label'));
    passages.forEach((passage) => message.append(node('blockquote', passage.text, 'message-reference')));
    $('conversation').append(message); message.scrollIntoView?.({ block: 'nearest', behavior: 'auto' });
  }
  async function consumeRun(run) {
    if (run.coverage && Object.hasOwn(run.coverage, 'extracted_factual_claims')) state.coverage = run.coverage;
    state.warnings = run.warnings || [];
    if (run.result.conversation_id) state.conversation = run.result.conversation_id;
    if (run.result.output_id) {
      state.output = await request('/outputs/' + run.result.output_id);
      $('export-target').value = 'output'; view('exhibit');
    }
    if (run.result.answer) addMessage('assistant', run.result.answer.answer, run.result.answer.passages || []);
    else if (run.operation === 'message') addMessage('assistant', 'Résultat disponible dans l’atelier. Les modifications restent à approuver.');
    await refresh();
    if (state.proposals.some((proposal) => proposal.status === 'pending') && run.operation === 'proposal') view('changes');
  }
  async function pollRun(run) {
    state.pending = run.run_id;
    const deadline = Date.now() + 360000;
    while (run.status !== 'completed') {
      if (['failed', 'cancelled'].includes(run.status)) {
        state.pending = null;
        throw new Error((run.error?.message || 'Traitement interrompu.') + (run.error?.code ? '\nCode : ' + run.error.code : ''));
      }
      if (Date.now() > deadline) throw new Error('Attente dépassée. La tâche peut continuer côté serveur ; utilisez « Reprendre le suivi » pour éviter de la soumettre à nouveau.');
      status(labels[run.phase] || 'Traitement en cours…');
      await new Promise((resolve) => setTimeout(resolve, 1500));
      run = await request('/runs/' + run.run_id);
    }
    state.pending = null;
    await consumeRun(run);
    status('Résultat prêt à être examiné.');
  }
  async function run(operation, payload) {
    if (state.pending) throw new Error('Une tâche est déjà en attente. Reprenez son suivi avant une nouvelle demande.');
    await ensureDocument();
    return pollRun(await request('/documents/' + state.doc.id + '/' + operation, 'POST', { ...payload, revision_id: state.doc.current_revision_id }, true));
  }
  async function analyze(checks) {
    view('analysis');
    const selected = checks || ['writing', 'internal_consistency', 'completeness', ...($('external-check').checked ? ['external_verification'] : [])];
    await run('analyses', { checks: selected, template: { required: ['title', 'achievement_period', 'description', 'human_impact'] } });
  }
  async function rewrite(instruction) {
    await ensureDocument();
    const ids = [...state.selected];
    if (!ids.length) throw new Error('Cochez au moins un paragraphe dans la vue Document.');
    await run('proposals', { instruction, selected_block_ids: ids });
  }
  async function decide(id, decision) {
    await request('/proposals/' + id + '/decisions', 'POST', { decision, expected_current_revision: state.doc.current_revision_id });
    if (decision === 'accept') {
      state.coverage = {}; state.warnings = [];
      if (state.output) state.output.status = 'stale';
      $('export-target').value = 'document';
    }
    await refresh();
    if (decision === 'accept') { await waitIndexed(); await refresh(); }
    status(decision === 'accept' ? 'Modification acceptée. La nouvelle révision est indexée.' : 'Proposition rejetée. Le document reste inchangé.');
  }
  async function approve() {
    if (!state.output) throw new Error('Générez d’abord une fiche.');
    state.output = await request('/outputs/' + state.output.id + '/decisions', 'POST', { decision: 'approve', expected_current_revision: state.doc.current_revision_id });
    renderExhibit(); status('Fiche approuvée. Vous pouvez l’exporter.');
  }
  async function exportResult(format) {
    await ensureDocument();
    const target = $('export-target').value;
    if (target === 'output' && state.output?.status !== 'approved') throw new Error('Relisez et approuvez la fiche avant son export.');
    const payload = target === 'output' ? { output_id: state.output.id } : { revision_id: state.doc.current_revision_id };
    const result = await request('/documents/' + state.doc.id + '/exports', 'POST', { format, ...payload });
    const response = await fetch(API + '/exports/' + result.id + '/download', { headers: { Authorization: 'Bearer ' + state.token }, signal: AbortSignal.timeout(20000) });
    if (!response.ok) throw new Error('Téléchargement indisponible. Vérifiez la révision et l’approbation.');
    const url = URL.createObjectURL(await response.blob());
    const link = node('a'); link.href = url; link.download = 'docagent-' + result.id + '.' + format;
    document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    status('Export téléchargé.');
  }
  async function perform(action) {
    if (state.busy) return;
    state.busy = true; $('error').hidden = true; status('Connexion au service documentaire…'); controls();
    try { await action(); }
    catch (error) {
      if (['REVISION_CONFLICT', 'STALE_PROPOSAL', 'STALE_OUTPUT'].includes(error.code)) await refresh().catch(() => {});
      $('error').textContent = error.message || 'Une erreur est survenue.'; $('error').hidden = false;
      status('Opération non terminée. Consultez le message ci-dessus.');
    } finally { state.busy = false; controls(); }
  }
  function reset() {
    state.token = ''; state.doc = null; state.original = ''; state.conversation = null; state.output = null;
    state.proposals = []; state.findings = []; state.claims = []; state.coverage = {}; state.warnings = []; state.selected = new Set(); state.pending = null; state.submission = null;
    ['raw-text', 'document-title', 'document-file', 'message'].forEach((id) => { $(id).value = ''; });
    $('content-kind').value = 'historical'; $('active-document').textContent = 'Aucun document actif.';
    $('workspace-heading').textContent = 'Votre document'; $('revision-label').textContent = 'Brouillon';
    $('output-status').textContent = 'Aucun résultat généré'; $('error').hidden = true; $('unresolved').replaceChildren();
    $('conversation').replaceChildren(node('li', 'Bonjour. Chargez vos notes et dites-moi ce que vous souhaitez en faire.', 'assistant-message'));
    $('export-target').value = 'document'; renderDocument(); renderAnalysis(); renderProposals(); renderExhibit(); controls(); view('document');
  }
  document.querySelectorAll('[data-view]').forEach((button) => button.addEventListener('click', () => view(button.dataset.view)));
  document.querySelectorAll('[data-action]').forEach((button) => button.addEventListener('click', () => {
    if (state.busy) return;
    const action = button.dataset.action;
    if (action === 'example') { reset(); $('document-title').value = 'La découverte du boson de Higgs'; $('raw-text').value = HIGGS; status('Exemple chargé. Lancez l’analyse pour obtenir des résultats réels.'); return; }
    if (action === 'reset') { reset(); status('Nouvelle session. Les anciens documents restent privés dans leur espace précédent.'); return; }
    perform(async () => {
      if (action === 'analyse') await analyze();
      else if (action === 'consistency') await analyze(['internal_consistency', 'completeness']);
      else if (action === 'verify') await analyze(['external_verification']);
      else if (action === 'improve') await rewrite('Améliore la grammaire et la clarté des paragraphes sélectionnés, sans inventer de faits et en conservant les incertitudes.');
      else if (action === 'rewrite') { const text = $('message').value.trim(); if (!text) throw new Error('Précisez la correction souhaitée.'); await rewrite(text); }
      else if (action === 'exhibit') { view('exhibit'); await run('summaries', { kind: 'exhibit_draft' }); }
      else if (action === 'approve') await approve();
      else if (action.startsWith('export-')) await exportResult(action.slice(7));
      else if (action === 'resume') { if (state.pending) await pollRun(await request('/runs/' + state.pending)); else { await ensureDocument(); await refresh(); status('Document indexé. Vous pouvez lancer une analyse.'); } }
    });
  }));
  $('chat-form').addEventListener('submit', (event) => {
    event.preventDefault(); const message = $('message').value.trim();
    if (!message || state.busy) return;
    perform(async () => {
      await ensureDocument(); addMessage('user', message); $('message').value = '';
      await run('messages', { message, ...(state.conversation ? { conversation_id: state.conversation } : {}), selected_block_ids: [...state.selected] });
    });
  });
  $('export-target').addEventListener('change', controls);
  request('/health/ready').then((ready) => {
    $('api-status').textContent = ready.capabilities.llm_configured ? 'API accessible' : 'API accessible · clé Groq requise';
    if (!ready.capabilities.research_configured) { $('external-check').checked = false; $('external-check').title = 'Configurez TAVILY_API_KEY pour la recherche externe.'; }
  }).catch(() => { $('api-status').textContent = 'API indisponible'; });
  controls();
})();
