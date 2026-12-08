/* Plain sentences for the desktop. Scores, gate ratios, and server field names stay here. */
(function (root) {
  'use strict';

  const DOMAIN_REASON = {
    goals: 'it is about the same aim',
    entities: 'it names the same things',
    emotional_valence: 'it has the same feeling',
    temporal_scope: 'it is about the same time',
    constraints: 'it shares the same limit',
  };

  const ABOUT = {
    goals: 'Aim',
    entities: 'Names',
    emotional_valence: 'Feeling',
    temporal_scope: 'Time',
    constraints: 'Limits',
  };

  function countPhrase(count, singular, plural, cap) {
    const n = Number(count) || 0;
    const many = plural || `${singular}s`;
    if (cap && n >= cap) return `${cap} or more ${many}`;
    return `${n} ${n === 1 ? singular : many}`;
  }

  function matchSentence(candidate) {
    if (!candidate) return 'It matched this search.';
    const domains = Object.entries(candidate.domain_scores || {})
      .filter(([, score]) => typeof score === 'number' && score > 0)
      .sort((a, b) => b[1] - a[1]);
    const gist = Number(candidate.gist_score) || 0;
    let reason = '';
    if (domains.length && domains[0][1] >= gist) {
      reason = DOMAIN_REASON[domains[0][0]] || 'it is about the same subject';
    } else if (gist > 0) {
      reason = 'the wording is close to what you searched for';
    } else if (candidate.link_neighbors && candidate.link_neighbors.length) {
      reason = 'it is connected to another memory';
    } else if (candidate.topic_gist_bonus) {
      reason = 'it is a summary of related memories';
    }
    return reason ? `Matches because ${reason}.` : 'It matched this search.';
  }

  function aboutPhrases(frame) {
    const phrases = [];
    const source = frame || {};
    for (const [key, label] of Object.entries(ABOUT)) {
      const values = Array.isArray(source[key]) ? source[key] : [];
      for (const value of values) {
        if (value) phrases.push({ label, value: String(value) });
      }
    }
    if (source.field) phrases.push({ label: 'Field', value: String(source.field) });
    return phrases;
  }

  function visibleSpaces(namespaces, tenant) {
    const list = Array.isArray(namespaces) ? namespaces : [];
    if (!tenant || tenant.key_scope === 'tenant') return list.slice();
    const agent = tenant.agent_id;
    return list.filter(space => space.read_policy === 'open' || space.write_policy === 'open' ||
      (space.agents || []).some(grant => grant.agent_id === agent && (grant.can_read || grant.can_write)));
  }

  function accessSentence(grant) {
    if (!grant) return 'No access.';
    if (grant.can_read && grant.can_write) return 'Can add and search.';
    if (grant.can_write) return 'Can add.';
    if (grant.can_read) return 'Can search.';
    return 'No access.';
  }

  function removeSpaceCopy(name) {
    return `Remove “${name}”? The memories in this space move back to private memory (Only you). They are not destroyed.`;
  }

  function mcpAddress(baseUrl) {
    return `${String(baseUrl || '').replace(/\/+$/, '')}/mcp/`;
  }

  function ago(iso, now) {
    if (!iso) return '';
    const then = new Date(iso).getTime();
    if (Number.isNaN(then)) return '';
    const minutes = Math.round(((now || Date.now()) - then) / 60000);
    if (minutes < 1) return 'just now';
    if (minutes < 60) return minutes === 1 ? '1 minute ago' : `${minutes} minutes ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return hours === 1 ? '1 hour ago' : `${hours} hours ago`;
    const days = Math.round(hours / 24);
    if (days === 1) return 'yesterday';
    if (days < 14) return `${days} days ago`;
    return new Date(iso).toLocaleDateString();
  }

  function healthLines(health, status) {
    const lines = [];
    const answered = !!(health && health.status === 'ok' && !health.error);
    if (!status || status.error) {
      lines.push({ label: 'Database', value: answered ? 'The host answered.' : 'Not responding', ok: answered });
      lines.push({ label: 'Model', value: 'Not available from this key', ok: null });
      lines.push({ label: 'Waiting to save', value: 'Not available from this key', ok: null });
      lines.push({ label: 'Version', value: 'Not available from this key', ok: null });
      return lines;
    }
    lines.push({ label: 'Database', value: status.db ? 'Working' : 'Not responding', ok: !!status.db });
    const llm = status.llm || {};
    let model = 'Working';
    let modelOk = true;
    if (llm.reachable === false) {
      model = 'Not responding';
      modelOk = false;
    } else if (llm.provider === 'local') {
      model = 'Working · on the host';
    }
    lines.push({ label: 'Model', value: model, ok: modelOk });
    const waiting = Number(status.inbox_pending) || 0;
    lines.push({
      label: 'Waiting to save',
      value: waiting === 0 ? 'None' : `${countPhrase(waiting, 'memory', 'memories')} waiting`,
      ok: true,
    });
    lines.push({ label: 'Version', value: status.version ? String(status.version) : 'Unknown', ok: true });
    return lines;
  }

  function dreamView(run, options) {
    const empty = { summaries: [], setAside: '', kept: '', added: '', note: '', replaced: '' };
    if (!run) {
      return {
        state: 'idle',
        headline: 'No dream has been started for this space.',
        detail: '',
        ...empty,
      };
    }
    const report = run.report || {};
    const status = String(run.status || '');
    if (report.skipped || status === 'skipped') {
      return {
        state: 'skipped',
        headline: 'A dream was already running, so this one did not start.',
        detail: 'Nothing new was written.',
        ...empty,
      };
    }
    if (status === 'running' || status === 'pending') {
      return {
        state: 'running',
        headline: 'Dreaming…',
        detail: 'This can take a moment. Original notes stay saved.',
        ...empty,
      };
    }
    if (status === 'failed') {
      return {
        state: 'failed',
        headline: 'This dream did not finish.',
        detail: 'Nothing new was saved by this attempt.',
        ...empty,
      };
    }
    const clusters = Array.isArray(report.clusters) ? report.clusters : [];
    const summaries = clusters.filter(cluster => cluster && cluster.gist_id != null).map(cluster => ({
      gistId: cluster.gist_id,
      folded: Array.isArray(cluster.source_ids) ? cluster.source_ids.length : 0,
      text: '',
    }));
    const made = Number(report.gists_created) || summaries.length;
    if (!summaries.length && made) {
      summaries.push({ gistId: null, folded: 0, text: `${countPhrase(made, 'summary', 'summaries')} written.` });
    }
    const demoted = Number(report.memories_demoted) || 0;
    const superseded = Number(report.memories_superseded) || 0;
    const pinnedKept = Number(report.supersessions_pinned) || 0;
    const replacedParts = [];
    if (superseded === 1) replacedParts.push('Replaced an older note.');
    else if (superseded) replacedParts.push(`Replaced ${countPhrase(superseded, 'older note', 'older notes')}.`);
    if (pinnedKept === 1) replacedParts.push('A pinned note was left in place.');
    else if (pinnedKept) replacedParts.push('Pinned notes were left in place.');
    const keptCount = Number(report.links_inherited) || 0;
    const addedCount = Number(report.links_added) || 0;
    const looked = Number(report.candidates_considered) || 0;
    const opts = options || {};
    const when = ago(run.finished_at || run.started_at, opts.now);
    let setAside = '';
    if (demoted === 1) setAside = '1 note was set aside. It is still saved, and it leaves search.';
    else if (demoted) setAside = `${countPhrase(demoted, 'note', 'notes')} were set aside. They are still saved, and they leave search.`;
    return {
      state: 'done',
      headline: opts.latest === false
        ? (when ? `Dream finished ${when}` : 'Dream finished')
        : 'Last dream finished',
      detail: `Looked at ${countPhrase(looked, 'memory', 'memories')} · made ${countPhrase(made, 'summary', 'summaries')} · found ${countPhrase(addedCount, 'new connection', 'new connections')}`,
      summaries,
      setAside,
      kept: keptCount ? `${countPhrase(keptCount, 'connection', 'connections')} kept.` : '',
      added: addedCount ? `${countPhrase(addedCount, 'new connection', 'new connections')} found.` : '',
      note: report.clusters_rejected_by_gate ? 'Some groups were left as they are.' : '',
      replaced: replacedParts.join(' '),
    };
  }

  function dreamSettled(status) {
    return status === 'completed' || status === 'succeeded' || status === 'failed' || status === 'skipped';
  }

  function ended(text) {
    const body = String(text || '').trim().replace(/\.+$/, '');
    return body ? `${body}.` : '';
  }

  function actionCount(items, action) {
    return (Array.isArray(items) ? items : []).filter(item => item && item.action === action).length;
  }

  function importSummary(report) {
    const source = report || {};
    const addedFiles = actionCount(source.gists, 'create');
    const updatedFiles = actionCount(source.gists, 'update');
    const addedMemories = actionCount(source.memories, 'create');
    let headline = 'Nothing new was added.';
    if (!addedFiles && !addedMemories && updatedFiles) {
      headline = `Updated ${countPhrase(updatedFiles, 'file', 'files')} already in this space.`;
    } else if (addedFiles || addedMemories) {
      headline = `Added ${countPhrase(addedFiles, 'file', 'files')} and ${countPhrase(addedMemories, 'memory', 'memories')}.`;
      if (updatedFiles) headline += ` Updated ${countPhrase(updatedFiles, 'file', 'files')} already in this space.`;
    }
    const violations = Array.isArray(source.violations) ? source.violations : [];
    const skipped = [];
    for (const path of Array.isArray(source.skipped_markdown) ? source.skipped_markdown : []) {
      const found = violations.find(item => item && item.path === path && item.message);
      const why = found ? ended(found.message) : '';
      skipped.push(why ? `Skipped ${path}: ${why}` : `Skipped ${path}.`);
    }
    for (const path of Array.isArray(source.ignored) ? source.ignored : []) {
      skipped.push(`Skipped ${path}: it is not a note.`);
    }
    return { headline, skipped };
  }

  function importProblems(report) {
    const violations = Array.isArray(report && report.violations) ? report.violations : [];
    const errors = violations.filter(item => item && item.severity === 'error');
    if (!errors.length) return ['These notes were not imported.'];
    return errors.map(item => {
      const why = ended(item.message || item.rule || 'needs a fix');
      return item.path ? `${item.path}: ${why}` : why;
    });
  }

  root.PestoWords = {
    countPhrase,
    matchSentence,
    aboutPhrases,
    visibleSpaces,
    accessSentence,
    removeSpaceCopy,
    removeAgentCopy(name) {
      return `Remove “${name}”? Its keys stop working and it can no longer use any space. Memories stay, in spaces and in Only you.`;
    },
    deletePrivateMemoriesCopy(name) {
      return `Delete “${name}”’s private memories? Only memories in Only you are deleted. Memories in a space stay. This cannot be undone.`;
    },
    privateMemoriesDeletedCopy(count) {
      const n = Number(count) || 0;
      if (!n) return 'No private memories were deleted.';
      const verb = n === 1 ? 'was' : 'were';
      return `${countPhrase(n, 'private memory', 'private memories')} ${verb} deleted.`;
    },
    mcpAddress,
    ago,
    healthLines,
    dreamView,
    dreamSettled,
    importSummary,
    importProblems,
  };
})(typeof window === 'undefined' ? globalThis : window);
