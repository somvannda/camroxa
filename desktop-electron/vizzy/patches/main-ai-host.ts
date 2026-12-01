/* CAMXORA-PATCH (scripts/sync-vizzy.mjs): AI command host.
 *
 * The AI command executors own validation, id resolution and transaction
 * grouping. This block only exposes the live editor closures so commands reuse
 * the same add/delete/duplicate/move paths as the UI.
 */
function aiRevisionHash(value: string): string {
  let hash = 0x811c9dc5;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}

installCommandHost({
  project,
  assets,
  history,
  revision: () =>
    aiRevisionHash(JSON.stringify({
      nodes: project.nodes.map((node) => ({
        id: node.id,
        name: node.name,
        start: node.start,
        duration: node.duration,
        visible: node.visible,
        z: node.z,
        trackRow: node.trackRow,
        solo: node.solo,
        shy: node.shy,
        ignoreTimeSpan: node.ignoreTimeSpan,
        analyzerId: node.analyzerId,
        mapping: [...node.objectMapping.entries()],
      })),
      layers: project.layers.map((layer) => ({
        id: layer.id,
        name: layer.name,
        enabled: layer.enabled,
        renderToBuffer: layer.renderToBuffer,
        audioAnalyzer: layer.audioAnalyzer ?? null,
        nodeIds: [...layer.nodeIds],
        camera: layer.camera ?? null,
        transform: layer.transform ?? null,
      })),
      effects: project.effects.map((effect) => ({
        id: effect.id,
        type: effect.type,
        enabled: effect.enabled,
        targets: [...effect.targets],
        params: effect.params,
        orderByTarget: effect.orderByTarget,
      })),
      automations: project.automations.map((automation) => ({
        id: automation.id,
        type: automation.type,
        enabled: automation.enabled,
        nodeId: automation.nodeId,
        propertyId: automation.propertyId,
        keyframes: automation.keyframes,
        connections: automation.connections,
        impact: automation.impact,
        formula: automation.formula,
      })),
      analyzers: project.analyzers.map((analyzer) => ({
        id: analyzer.id,
        name: analyzer.name,
        users: [...analyzer.users],
        range: [...analyzer.frequencyRange],
      })),
      assets: project.assets.map((asset) => ({ id: asset.id, url: asset.url })),
      history: history.labels().length,
    })),
  findNode,
  findLayer: (layerId) => project.layers.find((layer) => layer.id === layerId),
  layerOfNode: (nodeId) =>
    project.layers.find((layer) => layer.nodeIds.includes(nodeId)),
  addNode: (kind, name, layerId, configure) => {
    let created: AnyNode | null = null;
    addNodeOfKind(kind, name, layerId, (node) => {
      created = node;
      configure?.(node);
    });
    if (!created) throw new Error(`Could not create ${name}.`);
    return created as AnyNode;
  },
  addAsset: (name, kind, url, width, height) => {
    const asset =
      kind === "image"
        ? assets.addImage(name, url, width ?? 0, height ?? 0)
        : assets.addVideo(name, url, width ?? 0, height ?? 0);
    registerAsset(asset);
    if (asset.kind === "image" && asset.url) void assets.load(asset);
    return asset;
  },
  deleteNode: (nodeId) => {
    if (!findNode(nodeId)) return false;
    selectedId = nodeId;
    multiSelection = new Set([nodeId]);
    deleteSelected();
    return !findNode(nodeId);
  },
  duplicateNode: (nodeId, layerId, name) => {
    const node = findNode(nodeId);
    if (!node) return null;
    return duplicateNode(node, layerId, {
      name,
      record: true,
      select: false,
    });
  },
  moveNodeToLayer: (nodeId, layerId, targetNodeId, after) => {
    moveNodeToLayer(nodeId, layerId, targetNodeId, after);
    return project.layers.some(
      (layer) => layer.id === layerId && layer.nodeIds.includes(nodeId),
    );
  },
  deleteLayer: (layerId) => {
    const layer = project.layers.find((entry) => entry.id === layerId);
    if (!layer) return false;
    deleteLayer(layer, { confirm: false });
    return !project.layers.some((entry) => entry.id === layerId);
  },
  bindAnalyzer,
  removeEffect,
  deleteAnalyzer: (analyzer) => {
    const existed = project.analyzers.includes(analyzer);
    deleteAnalyzer(analyzer);
    return existed && !project.analyzers.includes(analyzer);
  },
  deleteAutomation: (automation) => {
    deleteAutomation(automation);
  },
  ensureAudioImpactNormaliser,
  refreshEffects: () => {
    refreshEffectViews();
  },
  refreshAnalyzers: () => {
    renderAnalyzerPanel();
    refreshInspector();
    refreshStack();
  },
  refreshAutomations: () => {
    refreshAutomationViews();
  },
  refreshAssets: () => {
    if (leftPanel === "media") renderMediaPanel();
    refreshStack();
  },
  refreshAll: () => {
    sortNodesByLayers();
    syncNodeOrder();
    refreshTree();
    refreshInspector();
    refreshStack();
  },
  refreshNode: () => {
    syncNodeOrder();
    refreshTree();
    refreshInspector();
    refreshStack();
  },
  refreshProject: () => {
    $("#project-name").textContent = project.name;
    renderer.resize();
    applyAudioSettings();
    updateResolutionControls();
    refreshTree();
    refreshInspector();
    refreshStack();
  },
  select,
  setStatus,
  newId,
});

/* CAMXORA-PATCH (scripts/sync-vizzy.mjs): read-only audio state for AI plans. */
Object.defineProperty(globalThis, "__camxoraAiAudioStatus", {
  configurable: true,
  value: () => ({
    loaded: Boolean(audioTrackName && decodedAudioBuffer),
    name: audioTrackName,
    duration: decodedAudioBuffer?.duration ?? 0,
    impactMax: project.audioImpactMax,
  }),
});

/* CAMXORA-PATCH (scripts/sync-vizzy.mjs): current editor selection for AI. */
Object.defineProperty(globalThis, "__camxoraAiSelection", {
  configurable: true,
  value: () => {
    const node = selectedId ? findNode(selectedId) : null;
    const layer = selectedLayerId
      ? project.layers.find((entry) => entry.id === selectedLayerId)
      : null;
    return {
      nodeId: selectedId,
      layerId: selectedLayerId,
      nodeName: node?.name ?? "",
      layerName: layer?.name ?? "",
    };
  },
});
