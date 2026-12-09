// Render the API's directed relationships in three dimensions. The force engine
// replaces link endpoints with node objects, so keep IDs for neighborhood queries.
function createGraphExplorer(host, elements, onSelect) {
  const nodes = [];
  const links = [];
  for (const {data} of elements) {
    if (data.source === undefined) nodes.push({...data});
    else links.push({...data, from: data.source, to: data.target});
  }
  const neighbors = new Map(nodes.map(node => [node.id, new Set()]));
  for (const link of links) {
    if (link.from !== link.to) {
      neighbors.get(link.from).add(link.to);
      neighbors.get(link.to).add(link.from);
    }
  }
  if (!nodes.length) {
    host.textContent = 'No nodes in this view.';
    return {search() {}, fit() {}, destroy() { host.replaceChildren(); }};
  }

  let selection = null;
  let query = '';
  let visible = null;
  let emphasizedLinks = null;
  const graph = new ForceGraph3D(host, {controlType: 'orbit'});
  const fillLight = graph.lights().find(light => light.isAmbientLight);
  const keyLight = graph.lights().find(light => light.isDirectionalLight);
  fillLight.intensity = 1.3;
  keyLight.position.set(-2, 3, 4);
  keyLight.intensity = 2.8;

  const nodeColor = node => {
    if (node === selection) return '#ffffff';
    if (visible && !visible.has(node.id)) return '#333446';
    return COL[node.type] || '#989ead';
  };
  const linkColor = link => {
    if (emphasizedLinks && !emphasizedLinks.has(link)) return '#272735';
    if (link.rel === 'CALLS') return '#b69aff';
    if (link.rel === 'CO_CHANGED_WITH') return '#dfad64';
    return emphasizedLinks ? '#b1abdf' : '#707388';
  };

  // Label a few well-connected landmarks. Hover exposes the full name of every node.
  const layer = document.createElement('div');
  layer.className = 'graph-labels';
  host.append(layer);
  const landmarks = [...nodes].sort((a, b) => neighbors.get(b.id).size - neighbors.get(a.id).size);
  const captions = Array.from({length: Math.min(nodes.length, 5)}, () => {
    const span = document.createElement('span');
    layer.append(span);
    return span;
  });
  let labeled = landmarks;
  function placeLabels() {
    const occupied = [];
    captions.forEach((span, i) => {
      const node = labeled[i];
      span.hidden = true;
      if (!node || !Number.isFinite(node.x)) return;
      const point = graph.graph2ScreenCoords(node.x, node.y, node.z);
      const x = Math.round(point.x + 8), y = Math.round(point.y - 8);
      const label = String(node.label || node.key);
      const width = Math.min(label.length * 7 + 10, 155);
      if (x < 0 || y < 0 || x + width > host.clientWidth || y + 18 > host.clientHeight ||
          occupied.some(box => Math.abs(box.y - y) < 19 && x < box.right && x + width > box.x)) return;
      occupied.push({x, y, right: x + width});
      span.textContent = label;
      span.style.transform = `translate(${x}px,${y}px)`;
      span.hidden = false;
    });
  }

  function highlight() {
    const hits = selection ? [selection] : query
      ? landmarks.filter(node => String(node.label || node.key).toLowerCase().includes(query)) : null;
    visible = null;
    emphasizedLinks = null;
    labeled = landmarks;
    if (hits) {
      const ids = new Set(hits.map(node => node.id));
      visible = new Set(ids);
      emphasizedLinks = new Set();
      for (const link of links) {
        if (!ids.has(link.from) && !ids.has(link.to)) continue;
        emphasizedLinks.add(link);
        visible.add(link.from);
        visible.add(link.to);
      }
      labeled = [...hits, ...landmarks.filter(node => visible.has(node.id) && !ids.has(node.id))];
    }
    graph.nodeColor(nodeColor).linkColor(linkColor);
    placeLabels();
  }

  function fit(duration = 0) {
    // Fit from simulation coordinates, which are available before mesh transforms
    // have been applied on the first render tick.
    const camera = graph.camera();
    const center = camera.position.clone().set(0, 0, 0);
    nodes.forEach(node => { center.x += node.x; center.y += node.y; center.z += node.z; });
    center.divideScalar(nodes.length);
    let radius = 8;
    for (const node of nodes) {
      radius = Math.max(radius, Math.hypot(node.x - center.x, node.y - center.y, node.z - center.z) + 8);
    }
    const halfFov = camera.fov * Math.PI / 360;
    const angle = Math.min(halfFov, Math.atan(Math.tan(halfFov) * camera.aspect));
    const offset = camera.position.clone().sub(graph.controls().target).normalize();
    graph.cameraPosition(offset.multiplyScalar(1.05 * radius / Math.sin(angle)).add(center), center, duration);
  }

  let initialFit = true;
  graph.width(host.clientWidth).height(host.clientHeight)
    .backgroundColor('#08132100').showNavInfo(false)
    .nodeColor(nodeColor).nodeOpacity(1).nodeResolution(16)
    .nodeVal(node => ({Developer: 5, File: 2.6, Commit: 0.75}[node.type] || 1.4))
    .nodeLabel(node => esc(node.type) + ' · ' + esc(node.label || node.key))
    .linkColor(linkColor).linkOpacity(0.7)
    .linkLabel(link => esc(link.rel))
    .linkDirectionalArrowLength(2.5).linkDirectionalArrowRelPos(0.78)
    .linkCurvature(link => link.from === link.to ? 0.55 : 0)
    .warmupTicks(30).cooldownTicks(80)
    .onEngineTick(() => {
      if (initialFit) { initialFit = false; fit(); }
      placeLabels();
    })
    .onNodeClick(node => {
      selection = node;
      highlight();
      onSelect(node, neighbors.get(node.id).size);
    })
    .onBackgroundClick(() => {
      selection = null;
      highlight();
      onSelect(null);
    })
    .graphData({nodes, links});

  graph.controls().addEventListener('change', placeLabels);
  let lastAspect = host.clientWidth / host.clientHeight;
  const observer = new ResizeObserver(() => {
    if (host.clientWidth && host.clientHeight) {
      graph.width(host.clientWidth).height(host.clientHeight);
      const aspect = host.clientWidth / host.clientHeight;
      if (!initialFit && Math.abs(Math.log(aspect / lastAspect)) > 0.3) fit();
      lastAspect = aspect;
      placeLabels();
    }
  });
  observer.observe(host);
  return {
    search(value) {
      query = value.trim().toLowerCase();
      selection = null;
      highlight();
      onSelect(null);
    },
    fit: () => fit(250),
    destroy() {
      observer.disconnect();
      graph.controls().removeEventListener('change', placeLabels);
      const renderer = graph.renderer();
      graph._destructor();
      renderer.forceContextLoss();
      host.replaceChildren();
    }
  };
}
