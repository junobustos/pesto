/* Read-only topic pages: current gist, history, evidence, pins, relations. */
(function (P) {
  "use strict";

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function clear(node) {
    node.innerHTML = "";
  }

  function provenanceLine(provenance) {
    if (!provenance) return "no provenance";
    const parts = [];
    if (provenance.source_type) parts.push("source " + provenance.source_type);
    if (provenance.source_id) parts.push(provenance.source_id);
    if (provenance.confidence !== undefined && provenance.confidence !== null) {
      parts.push("confidence " + provenance.confidence);
    }
    if (provenance.evidence_count) parts.push("evidence " + provenance.evidence_count);
    if (provenance.verified) parts.push("verified");
    return parts.length ? parts.join(" · ") : "provenance recorded";
  }

  function relationLine(relation) {
    const direction = relation.direction === "incoming" ? "from" : "to";
    return relation.type + " " + direction + " #" + relation.other_action_id;
  }

  function renderPage(container, page) {
    clear(container);
    const back = el("button", "ghost-btn topic-back", "All topics");
    back.type = "button";
    back.addEventListener("click", () => {
      if (container._showList) container._showList();
    });
    container.appendChild(back);

    const title = el("h3", null, page.title || page.slug);
    container.appendChild(title);
    const meta = [
      page.slug,
      page.pinned ? "topic pinned" : "topic unpinned",
      "revision " + page.gist_revision,
      page.gist_origin ? "origin " + page.gist_origin : "no gist yet",
      page.allow_dream_overwrite ? "dream may overwrite" : "dream overwrite off",
    ];
    container.appendChild(el("p", "topic-meta", meta.join(" · ")));
    if (page.rebuild_state && page.rebuild_state !== "idle") {
      container.appendChild(el("p", "topic-meta", "rebuild " + page.rebuild_state));
    }
    if (page.rebuild_error) {
      container.appendChild(el("p", "topic-meta", page.rebuild_error));
    }

    const gistSection = el("section", "topic-section");
    gistSection.appendChild(el("h4", null, "Current gist"));
    if (!page.gist) {
      gistSection.appendChild(el("p", "topic-meta", "No gist yet."));
    } else {
      const card = el("article", "topic-card");
      card.appendChild(el("p", "topic-gist", page.gist.text));
      const flags = [
        page.gist.pinned ? "pinned" : "unpinned",
        page.gist.archived ? "archived" : "live",
        provenanceLine(page.gist.provenance),
      ];
      card.appendChild(el("p", "topic-meta", flags.join(" · ")));
      if (page.gist.relations && page.gist.relations.length) {
        card.appendChild(el(
          "p",
          "topic-meta",
          page.gist.relations.map(relationLine).join("; ")
        ));
      }
      gistSection.appendChild(card);
    }
    container.appendChild(gistSection);

    const history = el("section", "topic-section");
    history.appendChild(el("h4", null, "Version history"));
    const versions = page.versions || [];
    if (!versions.length) {
      history.appendChild(el("p", "topic-meta", "No versions yet."));
    }
    for (const version of versions) {
      const card = el("article", "topic-card");
      const when = version.superseded_at ? "superseded " + version.superseded_at : "current";
      card.appendChild(el(
        "p",
        "topic-meta",
        "revision " + version.revision + " · #" + version.action_id + " · " + when
      ));
      card.appendChild(el("p", null, version.text));
      history.appendChild(card);
    }
    container.appendChild(history);

    const evidence = el("section", "topic-section");
    evidence.appendChild(el("h4", null, "Attached memories"));
    const items = page.evidence || [];
    if (!items.length) {
      evidence.appendChild(el("p", "topic-meta", "No attached memories."));
    }
    for (const item of items) {
      const card = el("article", "topic-card");
      card.appendChild(el("p", null, item.text));
      const flags = [
        "#" + item.action_id,
        item.agent_id || "unknown agent",
        item.pinned ? "pinned" : "unpinned",
        item.archived ? "archived" : "live",
        item.superseded ? "superseded" : null,
        item.contradicted ? "contradicted" : null,
        provenanceLine(item.provenance),
      ].filter(Boolean);
      card.appendChild(el("p", "topic-meta", flags.join(" · ")));
      if (item.relations && item.relations.length) {
        card.appendChild(el(
          "p",
          "topic-meta",
          item.relations.map(relationLine).join("; ")
        ));
      }
      evidence.appendChild(card);
    }
    container.appendChild(evidence);
  }

  function renderList(container, topics, onOpen) {
    clear(container);
    container.appendChild(el("h3", null, "Topics"));
    if (!topics.length) {
      container.appendChild(el("p", "topic-meta", "No topics in this space."));
      return;
    }
    const list = el("ul", "topic-list");
    for (const topic of topics) {
      const item = el("li");
      const button = el(
        "button",
        "ghost-btn",
        (topic.title || topic.slug) + " · rev " + topic.gist_revision
      );
      button.type = "button";
      button.addEventListener("click", () => onOpen(topic.slug));
      item.appendChild(button);
      list.appendChild(item);
    }
    container.appendChild(list);
  }

  function init(app) {
    const button = document.getElementById("topics-btn");
    const dialog = document.getElementById("topics-modal");
    const body = document.getElementById("topics-body");
    if (!button || !dialog || !body) return;

    async function showList() {
      const scope = app.scope();
      if (!scope.namespaceId) {
        clear(body);
        body.appendChild(el("h3", null, "Topics"));
        body.appendChild(el(
          "p",
          "topic-meta",
          "Topics live in a shared space. Select one on the left."
        ));
        return;
      }
      const listed = await app.client.listTopics({
        namespaceId: scope.namespaceId,
        agentId: scope.agentId,
      });
      renderList(body, listed.topics || [], (slug) => {
        showTopic(slug).catch((error) => app.toast(String(error.message || error), true));
      });
    }

    async function showTopic(slug) {
      const scope = app.scope();
      const page = await app.client.getTopic({
        namespaceId: scope.namespaceId,
        slug,
        agentId: scope.agentId,
      });
      body._showList = () => {
        showList().catch((error) => app.toast(String(error.message || error), true));
      };
      renderPage(body, page);
    }

    button.addEventListener("click", () => {
      dialog.showModal();
      showList().catch((error) => app.toast(String(error.message || error), true));
    });
    document.getElementById("topics-close").addEventListener("click", () => dialog.close());
  }

  P.panels.topics = { init, renderPage, renderList };
})(window.Playground);
