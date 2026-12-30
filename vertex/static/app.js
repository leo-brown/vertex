const $ = (id) => document.getElementById(id);
const state = {library:null,project:null,selected:null,mode:'assembly',appearance:'shaded',viewer:null,sceneFailed:false,visible:new Map(),isolate:false,token:0,geometryToken:null,purchaseSaving:false};
const html = (value) => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const human = value => String(value ?? '').replace(/[_-]/g,' ').replace(/\b\w/g,char=>char.toUpperCase());
const number = (value, digits=1) => Number.isFinite(Number(value)) ? Number(value).toLocaleString(undefined,{maximumFractionDigits:digits}) : '—';
const linkURL = value => {try {const u=new URL(String(value),location.href);return ['http:','https:'].includes(u.protocol) ? u.href : '#';} catch {return '#';}};
const safeColor = value => /^#[0-9a-f]{3,8}$/i.test(value ?? '') ? value : '#94a9c5';
const getPart = () => state.project?.parts?.find(part=>part.id===state.selected) ?? null;
const setMessage = text => {$('model-status').textContent=text ?? '';};
const makeLink = (label,url,primary=false,download=false) => `<a class="button ${primary?'primary':''}" href="${html(linkURL(url))}" ${download?'download':''} ${download?'':'target="_blank" rel="noopener"'}>${html(label)}</a>`;

async function request(url,options={}) {const response=await fetch(url,{cache:'no-store',...options});if(!response.ok){let error;try{error=await response.json();}catch{}throw new Error(error?.error?.message ?? error?.error ?? `Project request failed (${response.status}).`);}return response.json();}

function showErrors(element, errors) {const list=(errors??[]).map(error=>typeof error==='string'?error:error.message ?? error.error ?? JSON.stringify(error));element.hidden=!list.length;element.innerHTML=list.length?`<ul>${list.map(error=>`<li>${html(error)}</li>`).join('')}</ul>`:'';}

function route(projectId,partId,push=false) {const url=new URL(location.href);url.searchParams.set('project',projectId);if(partId)url.searchParams.set('part',partId);else url.searchParams.delete('part');history[push?'pushState':'replaceState']({},'',url);}

const categoryOf = project => project.category?.trim() || '';

function updateCategories() {
  const categories = [...new Set(state.library.projects.map(categoryOf))];
  const names = categories.filter(Boolean).sort((a, b) => a.localeCompare(b));
  $('categories').replaceChildren(...names.map(name => new Option(name, name)));
  const filter = $('project-category');
  const selected = filter.selectedIndex > 0 ? filter.value : null;
  filter.hidden = !names.length;
  filter.replaceChildren(new Option('All categories', ''));
  for (const name of names) filter.add(new Option(name, name));
  if (categories.includes('')) filter.add(new Option('Uncategorised', ''));
  if (selected !== null) {
    const index = Array.from(filter.options).findIndex((option, i) => i > 0 && option.value === selected);
    filter.selectedIndex = Math.max(index, 0);
  }
}

function renderLibrary() {
  const query = $('project-search').value.trim().toLowerCase();
  const filter = $('project-category');
  const projects = state.library?.projects ?? [];
  const visible = projects.filter(project => {
    const category = categoryOf(project);
    if (filter.selectedIndex > 0 && filter.value !== category) return false;
    return [project.name, project.description, category, ...(project.tags ?? [])]
      .join(' ').toLowerCase().includes(query);
  });
  $('project-count').textContent = visible.length;
  const list = $('project-list');
  list.replaceChildren();
  if (!visible.length) {
    if (projects.length) list.innerHTML = '<p class="no-results">No matching projects.</p>';
    return;
  }

  const groups = new Map();
  for (const project of visible) {
    const category = categoryOf(project);
    if (!groups.has(category)) groups.set(category, []);
    groups.get(category).push(project);
  }
  const names = [...groups.keys()].filter(Boolean).sort((a, b) => a.localeCompare(b));
  if (groups.has('')) names.push('');
  for (const category of names) {
    const items = groups.get(category);
    if (!$('project-category').hidden) {
      const heading = document.createElement('h2');
      heading.className = 'category-heading';
      heading.textContent = category || 'Uncategorised';
      list.append(heading);
    }
    for (const project of items) list.append(projectCard(project));
  }
}

function projectCard(project) {
  const card = document.createElement('a');
  card.className = 'project-card';
  card.href = '?project=' + encodeURIComponent(project.id);
  const count = project.part_count ?? 0;
  card.innerHTML = `<span class="project-preview">No preview available</span>
    <span class="project-card-name">${html(project.name)}</span>
    <span class="project-card-meta">${number(count, 0)} ${count === 1 ? 'part' : 'parts'}</span>`;
  const preview = card.querySelector('.project-preview');
  const image = project.thumbnail_url;
  if (image) {
    const img = document.createElement('img');
    img.alt = '';
    img.loading = 'lazy';
    img.onerror = () => { preview.textContent = 'No preview available'; };
    img.src = linkURL(image);
    preview.replaceChildren(img);
  }
  card.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    loadProject(project.id, {push: true});
  });
  return card;
}

function showGallery() {
  ++state.token;
  state.viewer?.dispose();
  state.viewer = null;
  state.project = null;
  state.selected = null;
  state.geometryToken = null;
  document.title = 'Vertex · 3D projects';
  $('project-content').hidden = true;
  $('back-to-gallery').hidden = true;
  $('global-status').textContent = '';
  const empty = !state.library.projects.length;
  $('gallery').hidden = empty;
  $('empty-library').hidden = !empty || state.library.read_only === true;
  if (empty && state.library.read_only) $('global-status').textContent = 'No projects in this library.';
}

function openRoute() {
  if (!state.library) return;
  const query = new URLSearchParams(location.search);
  const id = query.get('project');
  if (!id || !state.library.projects.length) return showGallery();
  const canonical = state.library.project_aliases?.[id] ?? id;
  if (!state.library.projects.some(project => project.id === canonical)) {
    showGallery();
    $('global-status').textContent = 'Project not found.';
    return;
  }
  return loadProject(canonical, {part: query.get('part')});
}

async function loadLibrary({projectId = null} = {}) {
  const button = $('refresh-library');
  button.disabled = true;
  try {
    state.library = await request('/api/library');
    const readOnly = state.library.read_only === true;
    for (const id of ['add-project', 'empty-add-project', 'edit-project', 'tab-shopping']) {
      $(id).hidden = readOnly;
    }
    if (readOnly && !$('panel-shopping').hidden) selectTab('overview');
    showErrors($('library-errors'), state.library.errors);
    updateCategories();
    renderLibrary();
    if (projectId) await loadProject(projectId, {push: true});
    else await openRoute();
  } catch (error) {
    $('global-status').textContent = `The library could not be opened. ${error.message}`;
  } finally {
    button.disabled = false;
  }
}

async function initViewer(token) {
  if (state.viewer) return state.viewer;
  const {PartViewer} = await import('./scene.js');
  if (token !== state.token) return;
  state.viewer = new PartViewer($('scene'));
  state.viewer.onSelect = id => id ? selectPart(id) : showAllParts();
  state.viewer.onError = error => {
    state.sceneFailed = true;
    setMessage(error.message);
  };
  return state.viewer;
}

function setAppearance(appearance) {
  if (appearance === 'colour' && $('appearance-colour').disabled) appearance = 'shaded';
  state.appearance = appearance;
  for (const mode of ['colour', 'shaded', 'wireframe']) {
    $(`appearance-${mode}`).setAttribute('aria-pressed', mode === appearance);
  }
  if (state.geometryToken === state.token) state.viewer?.setAppearance(appearance);
}

async function loadProject(id,{push=false,part=null}={}) {
  const token=++state.token;
  state.geometryToken=null;
  if (push) route(id, null, true);
  $('gallery').hidden = true;
  $('empty-library').hidden = true;
  $('back-to-gallery').hidden = false;
  $('project-content').hidden = true;
  $('global-status').textContent='Opening project…';
  try {
    const project=await request(`/api/projects/${encodeURIComponent(id)}`);
    if(token!==state.token)return;
    state.project=project;
    state.purchaseSaving=false;
    const available=project.parts??[];
    state.selected=available.some(item=>item.id===part)?part:(available.find(item=>!item.optional&&item.assembly_url)?.id??available[0]?.id??null);
    state.mode=available.find(item=>item.id===state.selected)?.assembly_url?'assembly':'print';
    state.isolate=false;state.visible=new Map(available.map(item=>[item.id,item.visible!==false]));
    $('explode').value=0;$('explode-value').value='0%';$('show-grid').checked=true;$('camera-view').value='iso';
    $('appearance-colour').disabled=!available.some(item=>item.assembly_url||item.print_url);
    setAppearance('colour');
    $('isolate-part').setAttribute('aria-pressed','false');$('isolate-part').textContent='Isolate selected part';
    $('project-title').textContent=project.name;
    $('project-description').textContent=project.description??'';
    renderAttribution(project.attribution);
    $('project-eyebrow').textContent=`${state.library?.name??'Your library'} / ${categoryOf(project) || 'Project'}`;
    $('project-status').textContent=human(project.status??'Project');
    $('project-status').classList.toggle('verified',project.status==='verified'||project.status==='complete');
    $('project-content').hidden=false;
    $('global-status').textContent='';
    document.title=`${project.name} · Vertex`;
    renderParts();renderDetails();renderResources();updateModeControls();
    showErrors($('project-errors'),project.errors);
    route(project.id,state.selected);
    if (push) {
      window.scrollTo(0, 0);
      $('project-title').focus({preventScroll: true});
    }
    $('scene').querySelector('.scene-error')?.remove();$('scene').querySelector('.scene-fallback')?.remove();
    if($('scene-placeholder'))$('scene-placeholder').hidden=false;
    setMessage('Loading project geometry…');
    try {
      const viewer=await initViewer(token);
      if(token!==state.token)return;
      await viewer.setProject(project,state.mode);
      if(token!==state.token)return;
      viewer.setSelected(state.selected);viewer.setGrid(true);viewer.setSolo(null);viewer.setExplode(0);
      state.geometryToken=token;
      $('appearance-colour').disabled=!viewer.hasAppearance;
      setAppearance(state.appearance);
      renderDetails();
      if($('scene-placeholder'))$('scene-placeholder').hidden=true;
      state.sceneFailed=false;setMessage(viewer.appearanceNotice);
    } catch(error) {
      if(token!==state.token)return;
      state.sceneFailed=true;
      if($('scene-placeholder'))$('scene-placeholder').hidden=true;
      const image=project.thumbnail_url??project.images?.[0]?.url;
      if(image){const img=document.createElement('img');img.src=linkURL(image);img.alt='Project preview';img.className='scene-fallback';$('scene').append(img);}
      setMessage(`3D preview unavailable: ${error.message}. Project files and images are still available.`);
    }
  } catch(error) {
    if (token !== state.token) return;
    showGallery();
    $('global-status').textContent = `This project could not be opened. ${error.message}`;
  }
}

function renderAttribution(credit) {
  const target = $('project-attribution');
  target.replaceChildren();
  target.hidden = !credit?.creator;
  if (target.hidden) return;
  target.append(`Model by ${credit.creator}`);
  for (const [label, url] of [['Original model', credit.source], [credit.license, credit.license_url]]) {
    if (!label) continue;
    target.append(' · ');
    if (!url || linkURL(url) === '#') {
      target.append(label);
      continue;
    }
    const link = document.createElement('a');
    link.href = linkURL(url);
    link.textContent = label;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    target.append(link);
  }
  if (credit.changes) {
    const changes = document.createElement('p');
    changes.textContent = credit.changes;
    target.append(changes);
  }
}

function renderParts() {
  const parts=state.project?.parts??[];
  $('parts-count').textContent=parts.length;
  $('parts-list').innerHTML=parts.map(part=>`<div class="part-row ${part.id===state.selected?'selected':''}" data-part-row="${html(part.id)}"><label class="part-visibility"><input type="checkbox" data-visible="${html(part.id)}" ${(state.mode==='print'?part.id===state.selected:state.visible.get(part.id))?'checked':''} aria-label="Show ${html(part.name)}" ${state.mode==='print'||!part.assembly_url?'disabled':''}></label><button class="part-select" type="button" data-part="${html(part.id)}" aria-pressed="${part.id===state.selected}"><span class="part-swatch" style="--swatch:${safeColor(part.color)}" aria-hidden="true"></span><span><span class="part-name">${html(part.name)}</span><span class="part-meta">${part.printable===false?'REFERENCE · DO NOT PRINT · ':part.optional?'OPTIONAL · ':''}${part.quantity>1?`${part.printable===false?'QTY':'PRINT'} ${html(part.quantity)} · `:''}${html(part.category??(part.assembly_url?'Assembly part':'Fit check'))}</span></span></button></div>`).join('');
  for(const button of $('parts-list').querySelectorAll('[data-part]'))button.addEventListener('click',()=>selectPart(button.dataset.part));
  for(const checkbox of $('parts-list').querySelectorAll('[data-visible]'))checkbox.addEventListener('change',()=>{state.visible.set(checkbox.dataset.visible,checkbox.checked);state.viewer?.setVisible(checkbox.dataset.visible,checkbox.checked);});
}

function renderDetails() {
  const part=getPart();if(!part){$('part-details').innerHTML='<p class="detail-description">Choose a part to see its dimensions and files.</p>';return;}
  let dimensions=part.dimensions_mm;
  if(!Array.isArray(dimensions)&&dimensions&&typeof dimensions==='object')dimensions=[dimensions.x??dimensions.width,dimensions.y??dimensions.depth,dimensions.z??dimensions.height];
  const dimensionMode=part.print_url?'print':'assembly';
  if(!Array.isArray(dimensions)&&state.geometryToken===state.token)dimensions=state.viewer?.getStats(part.id,dimensionMode)?.dimensions;
  const valid=part.mesh_validation;
  const reference=part.printable===false;
  const projectFile=!reference && state.project.files?.find(file=>
    file.part_id===part.id && file.url && /\.3mf$/i.test(file.path)
  );
  const passed=valid&&(valid.watertight??valid.closed)&&(valid.consistent_winding??true)&&(valid.connected_components??1)===1;
  $('part-details').innerHTML=`<div class="eyebrow">${reference?'Reference part · do not print':part.optional?'Optional part':'Selected part'}</div><h3>${html(part.name)}</h3><p class="detail-description">${html(part.description??'')}</p>${reference?'<p class="reference-notice">This is a separate reference component. It is excluded from the printable STL files. Use its visibility checkbox to hide it.</p>':''}${Array.isArray(dimensions)?`<div class="dimensions">${dimensions.slice(0,3).map((value,index)=>`<div class="dimension"><span class="dimension-value">${number(value)}</span><span class="dimension-label">${['Width','Depth','Height'][index]} · ${html(state.project.units??'mm')}</span></div>`).join('')}</div><p class="dimension-note">${dimensionMode==='print'?'In the supplied print orientation':'In the assembly orientation'}</p>`:''}<div class="part-property"><span>Quantity</span><strong>${html(part.quantity??1)}</strong></div>${part.volume_mm3&&!reference?`<div class="part-property"><span>Solid volume</span><strong>${number(part.volume_mm3/1000)} cm³</strong></div>`:''}${valid?`<div class="part-property"><span>Mesh check</span><strong class="${passed?'pass-label':''}">${passed?'Watertight':'Check required'}</strong></div>`:''}<div class="download-actions">${projectFile?makeLink('Print 3MF',projectFile.url,true,true):''}${part.print_url&&!reference?makeLink('Print STL',part.print_url,!projectFile,true):''}${part.cad_url?makeLink(reference?'Reference STEP':'Edit STEP',part.cad_url,false,true):''}</div>${part.print_orientation&&!reference?`<p class="orientation-note"><strong>Print orientation</strong><br>${html(part.print_orientation)}</p>`:''}`;
}

async function selectPart(id) {
  if(!state.project?.parts?.some(part=>part.id===id))return;
  if(state.selected===id)return showAllParts();
  state.selected=id;
  if(!getPart().assembly_url&&getPart().print_url&&state.mode==='assembly')await setMode('print');
  if(!getPart().print_url&&getPart().assembly_url&&state.mode==='print')await setMode('assembly');
  if(state.mode==='assembly'){state.visible.set(id,true);state.viewer?.setVisible(id,true);}
  state.viewer?.setSelected(id);
  if(state.isolate)state.viewer?.setSolo(id);
  updateModeControls();renderParts();renderDetails();route(state.project.id,id);
}

function updateModeControls() {
  $('mode-assembly').setAttribute('aria-pressed',state.mode==='assembly');$('mode-print').setAttribute('aria-pressed',state.mode==='print');
  $('mode-assembly').disabled=!(state.project?.parts??[]).some(part=>part.assembly_url);
  $('mode-print').disabled=!getPart()?.print_url;
  $('show-all-parts').disabled=!(state.project?.parts??[]).some(part=>part.assembly_url);
  $('explode').disabled=state.mode==='print';$('isolate-part').disabled=state.mode==='print'||!state.selected;
  $('scene-hint').textContent=state.mode==='print'||state.isolate?'Showing one part · Show all parts to return':'Drag to orbit · scroll to zoom · click a part';
}

async function showAllParts() {
  if(!state.project)return;
  const assemblyParts=state.project.parts.filter(part=>part.assembly_url);
  if(!assemblyParts.length)return;
  state.selected=null;
  state.mode='assembly';
  state.isolate=false;
  $('explode').value=0;$('explode-value').value='0%';
  $('isolate-part').setAttribute('aria-pressed','false');
  $('isolate-part').textContent='Isolate selected part';
  for(const part of state.project.parts){const visible=Boolean(part.assembly_url);state.visible.set(part.id,visible);state.viewer?.setVisible(part.id,visible);}
  if(state.viewer&&!state.sceneFailed){
    await state.viewer.setMode('assembly');
    state.viewer.setSelected(null);
    state.viewer.setExplode(0);
    state.viewer.setSolo(null);
  }
  updateModeControls();renderParts();renderDetails();route(state.project.id,null);
}

async function setMode(mode) {
  if(!state.project)return;
  if(mode==='assembly'&&!state.project.parts.some(part=>part.assembly_url))return;
  if(mode==='print'&&!getPart()?.print_url)return;
  if(mode==='assembly'&&!getPart()?.assembly_url){state.selected=state.project.parts.find(part=>part.assembly_url)?.id??state.selected;}
  state.mode=mode;
  if(mode==='print'){state.isolate=false;$('isolate-part').setAttribute('aria-pressed','false');$('isolate-part').textContent='Isolate selected part';}
  try{if(state.viewer&&!state.sceneFailed){await state.viewer.setMode(mode);state.viewer.setSelected(state.selected);state.viewer.setSolo(state.isolate?state.selected:null);}}catch(error){setMessage(error.message);}
  updateModeControls();renderParts();renderDetails();route(state.project.id,state.selected);
}

const inlineLinks=(items)=>items.filter(item=>item.url).map(item=>`<a href="${html(linkURL(item.url))}" target="_blank" rel="noopener">${html(item.label??item.name??'Open file')} ↗</a>`).join('');

function renderResources() {
  const p=state.project,params=p.parameters_data??{},settings=p.print_settings??{};
  const notes=p.notes??[];
  const hardware=p.hardware??[];
  const documents=[...(p.documents??[]),...(p.files??[]),{label:'project.json',url:p.manifest_url}];
  const specs=Object.entries(settings).map(([key,value])=>[human(key),formatParameter(value)]);
  $('panel-overview').innerHTML=`<div class="overview-grid"><div>${notes.length?`<h3>Before printing</h3><ul class="notes-list">${notes.map(note=>`<li>${html(note)}</li>`).join('')}</ul>`:''}${p.assembly_notes?.length?`<h3>Assembly</h3><ol class="notes-list">${p.assembly_notes.map(note=>`<li>${html(note)}</li>`).join('')}</ol>`:''}${hardware.length?`<h3>Hardware</h3>${hardware.map(item=>`<div class="hardware-item"><div class="hardware-name">${item.quantity?`${html(item.quantity)} × `:''}${item.url?`<a href="${html(linkURL(item.url))}" target="_blank" rel="noopener">${html(item.name)} ↗</a>`:html(item.name)}</div>${item.notes?`<p>${html(item.notes)}</p>`:''}</div>`).join('')}`:''}</div><div>${specs.length?`<h3>Print starting points</h3><dl class="spec-list">${specs.map(([key,value])=>`<div><dt>${html(key)}</dt><dd>${html(value)}</dd></div>`).join('')}</dl>`:''}${documents.length?`<h3>Project files</h3><div class="resource-links">${inlineLinks(documents)}</div>`:''}${p.validation_data?`<p class="validation-summary">${p.validation_data.passed?'Digital geometry checks passed.':'Digital geometry checks are available in the project files.'} Physical fit still needs checking against your hardware.</p>`:''}</div></div>`;
  const groups=Object.entries(params).filter(([,value])=>value&&typeof value==='object'&&!Array.isArray(value));
  const scalarParameters=Object.entries(params).filter(([,value])=>!value||typeof value!=='object'||Array.isArray(value));
  if(scalarParameters.length)groups.unshift(['Dimensions',Object.fromEntries(scalarParameters)]);
  $('panel-parameters').innerHTML=`<p class="parameter-intro">These are the saved design dimensions. Edit the project’s parameter file and run its build script to regenerate the models, then refresh this view. Values are in ${html(p.units??'mm')} unless their label says otherwise.</p>${groups.length?`<div class="parameter-groups">${groups.map(([name,values])=>`<section class="parameter-group"><h3>${html(human(name))}</h3>${Object.entries(values).map(([key,value])=>`<div class="parameter-row"><span class="parameter-key">${html(human(key))}</span><span class="parameter-value">${html(formatParameter(value))}</span></div>`).join('')}</section>`).join('')}</div>`:'<p>No parameter file is linked to this project.</p>'}`;
  const images=(p.images??[]).filter(image=>image.url);
  $('panel-images').innerHTML=images.length?`<div class="image-gallery">${images.map(image=>`<figure class="gallery-image"><a href="${html(linkURL(image.url))}" target="_blank" rel="noopener"><img src="${html(linkURL(image.url))}" alt="${html(image.label??'Project image')}" loading="lazy"></a><figcaption>${html(image.label??'Project image')}</figcaption></figure>`).join('')}</div>`:'<p>No images are linked to this project.</p>';
  if (!state.library.read_only) renderPurchases();
}

function renderPurchases() {
  const items=state.project?.hardware??[];
  const bought=items.filter(item=>item.purchased).length;
  $('shopping-count').textContent=items.length?`${bought}/${items.length}`:'';
  $('panel-shopping').innerHTML=`<div class="shopping-heading"><div><h3>Parts to buy</h3><p>Tick an item when you have bought the full quantity. Your checklist is saved with this project on the server.</p></div><span class="shopping-progress">${bought} of ${items.length} purchased</span></div><div class="purchase-list">${items.map(item=>`<div class="purchase-row ${item.purchased?'purchased':''}"><label class="purchase-label"><input type="checkbox" data-purchase="${html(item.id)}" ${item.purchased?'checked':''} ${state.purchaseSaving?'disabled':''} aria-label="Purchased: ${html(item.name)}"><span><span class="purchase-name">${item.quantity?`${html(item.quantity)} × `:''}${html(item.name)}</span>${item.notes?`<span class="purchase-notes">${html(item.notes)}</span>`:''}</span></label>${item.url?`<a class="supplier-link" href="${html(linkURL(item.url))}" target="_blank" rel="noopener">Supplier ↗</a>`:''}<span class="purchase-state">${item.purchased?'Purchased':'To buy'}</span></div>`).join('')||'<p>No shopping items have been added to this project yet.</p>'}</div><p id="purchase-status" class="purchase-status" role="status" aria-live="polite">${state.purchaseSaving?'Saving…':''}</p>`;
  for(const checkbox of $('panel-shopping').querySelectorAll('[data-purchase]'))checkbox.addEventListener('change',()=>savePurchase(checkbox.dataset.purchase,checkbox.checked));
}

async function savePurchase(itemId,purchased) {
  if(state.purchaseSaving||!state.project)return;
  const project=state.project;
  state.purchaseSaving=true;
  for(const checkbox of $('panel-shopping').querySelectorAll('[data-purchase]'))checkbox.disabled=true;
  $('purchase-status').textContent='Saving…';
  let message;
  try {
    const response=await fetch(`/api/projects/${encodeURIComponent(project.id)}/purchases`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({purchased:{[itemId]:purchased}})});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error??'Could not save the checklist.');
    project.purchases_data=data;
    for(const item of project.hardware??[])item.purchased=data.purchased[item.id]===true;
    message='Saved.';
  } catch(error){message=`Not saved: ${error.message}`;}
  if(state.project!==project)return;
  state.purchaseSaving=false;
  renderPurchases();
  $('purchase-status').textContent=message;
  $('panel-shopping').querySelector(`[data-purchase="${itemId}"]`)?.focus({preventScroll:true});
}

function formatParameter(value) {if(typeof value==='number')return number(value,3);if(Array.isArray(value))return value.map(formatParameter).join(' / ');if(typeof value==='object'&&value!==null)return Object.entries(value).map(([k,v])=>`${human(k)}: ${formatParameter(v)}`).join(', ');return String(value??'—');}

function selectTab(id) {
  for(const button of document.querySelectorAll('.resource-tabs [role=tab]')){const selected=button.id===`tab-${id}`;button.setAttribute('aria-selected',selected);button.tabIndex=selected?0:-1;$(button.getAttribute('aria-controls')).hidden=!selected;}
}

$('project-search').addEventListener('input',renderLibrary);
$('project-category').addEventListener('change',renderLibrary);
$('refresh-library').addEventListener('click',()=>loadLibrary());
$('mode-assembly').addEventListener('click',()=>setMode('assembly'));
$('mode-print').addEventListener('click',()=>setMode('print'));
$('show-all-parts').addEventListener('click',showAllParts);
$('show-grid').addEventListener('change',event=>state.viewer?.setGrid(event.target.checked));
for(const mode of ['colour','shaded','wireframe'])$(`appearance-${mode}`).addEventListener('click',()=>setAppearance(mode));
$('fit-view').addEventListener('click',()=>state.viewer?.setView('fit'));
$('camera-view').addEventListener('change',event=>state.viewer?.setView(event.target.value));
$('explode').addEventListener('input',event=>{$('explode-value').value=`${event.target.value}%`;state.viewer?.setExplode(Number(event.target.value)/100);});
$('isolate-part').addEventListener('click',()=>{state.isolate=!state.isolate;$('isolate-part').setAttribute('aria-pressed',state.isolate);$('isolate-part').textContent=state.isolate?'Exit isolation':'Isolate selected part';state.viewer?.setSolo(state.isolate?state.selected:null);updateModeControls();});
const modelViewer = $('model-viewer');
const fullScreenButton = $('full-screen');

function setFullScreen(active) {
  modelViewer.classList.toggle('full-screen', active);
  fullScreenButton.textContent = active ? 'Exit full screen' : 'Full screen';
  if (!active) fullScreenButton.focus({preventScroll:true});
}

document.addEventListener('fullscreenchange', () => {
  setFullScreen(document.fullscreenElement === modelViewer);
});

fullScreenButton.addEventListener('click', async () => {
  if (document.fullscreenElement === modelViewer) {
    await document.exitFullscreen();
    return;
  }
  if (modelViewer.classList.contains('full-screen')) {
    setFullScreen(false);
    return;
  }
  // Browsers that restrict the Fullscreen API can still fill the viewport.
  if (document.fullscreenEnabled && modelViewer.requestFullscreen) {
    try {
      await modelViewer.requestFullscreen();
      return;
    } catch {
      // Fall back to the in-page view when the browser denies the request.
    }
  }
  setFullScreen(true);
});

window.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
  if (modelViewer.classList.contains('full-screen')) {
    if (!document.fullscreenElement) setFullScreen(false);
    return;
  }
  if (!['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName)) showAllParts();
});
for(const button of document.querySelectorAll('.resource-tabs [role=tab]'))button.addEventListener('click',()=>selectTab(button.id.replace('tab-','')));
document.querySelector('.resource-tabs').addEventListener('keydown',event=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;const buttons=[...document.querySelectorAll('.resource-tabs [role=tab]:not([hidden])')];let index=buttons.findIndex(button=>button.getAttribute('aria-selected')==='true');index=event.key==='Home'?0:event.key==='End'?buttons.length-1:(index+(event.key==='ArrowRight'?1:-1)+buttons.length)%buttons.length;event.preventDefault();selectTab(buttons[index].id.replace('tab-',''));buttons[index].focus();});
for (const dialog of document.querySelectorAll('.project-dialog')) {
  dialog.querySelector('.cancel').addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => {
    if (dialog.querySelector('.cancel').disabled) event.preventDefault();
  });
}

async function submitProjectForm(form, action) {
  const status = form.querySelector('[role=status]');
  const buttons = form.querySelectorAll('button');
  const fields = form.querySelectorAll('input:enabled, textarea:enabled');
  for (const field of [...fields, ...buttons]) field.disabled = true;
  status.textContent = form.id === 'upload-form' ? 'Uploading…' : 'Saving…';
  try {
    const result = await action();
    form.closest('dialog').close();
    $('project-search').value = '';
    $('project-category').selectedIndex = 0;
    await loadLibrary({projectId:form.id === 'upload-form' ? result.id : null});
  } catch (error) {
    status.textContent = error.message;
  } finally {
    for (const field of [...fields, ...buttons]) field.disabled = false;
  }
}

function openUpload() {
  $('upload-form').reset();
  $('upload-status').textContent = '';
  $('upload-name-field').hidden = true;
  $('upload-name').disabled = true;
  $('upload-form').querySelector('[type=submit]').disabled = true;
  $('upload-dialog').showModal();
}

$('add-project').addEventListener('click', openUpload);
$('empty-add-project').addEventListener('click', openUpload);
$('project-file').addEventListener('change', () => {
  const file = $('project-file').files[0];
  const mesh = /\.stl$/i.test(file?.name);
  $('upload-name-field').hidden = !mesh;
  $('upload-name').disabled = !mesh;
  $('upload-name').value = mesh ? file.name.slice(0,-4).slice(0,160) : '';
  const valid = mesh || /\.zip$/i.test(file?.name);
  $('upload-status').textContent = valid || !file ? '' : 'Choose an STL or ZIP file.';
  $('upload-form').querySelector('[type=submit]').disabled = !valid;
});

$('upload-form').addEventListener('submit', event => {
  event.preventDefault();
  const file = $('project-file').files[0];
  const headers = {'Content-Type': 'application/zip'};
  const category = $('upload-category').value.trim();
  if (category) headers['X-Project-Category'] = encodeURIComponent(category);
  if (/\.stl$/i.test(file.name)) {
    headers['Content-Type'] = 'model/stl';
    headers['X-Project-Name'] = encodeURIComponent($('upload-name').value.trim());
  }
  submitProjectForm(event.currentTarget, () => request('/api/projects', {method:'POST', headers, body:file}));
});

let metadata;
let metadataId;
const textFields = ['name','description','status','version'];
const listFields = ['tags','notes','assembly_notes'];
const creditFields = ['creator','source','license','license_url','changes'];

function showMetadataFields() {
  const manifest = metadata.manifest;
  $('edit-category').value = categoryOf(manifest);
  for (const key of textFields) $('edit-'+key).value = manifest[key] ?? '';
  for (const key of listFields) $('edit-'+key).value = (manifest[key] ?? []).join(key === 'tags' ? ', ' : '\n');
  for (const key of creditFields) $('credit-'+key).value = manifest.attribution?.[key] ?? '';
  $('attribution-fields').open = Boolean(manifest.attribution);
  $('metadata-fields').hidden = false;
  $('json-field').hidden = true;
  $('toggle-json').textContent = 'Edit parts, hardware and settings in JSON';
}

function readMetadataFields() {
  const manifest = {...metadata.manifest};
  if (!$('json-field').hidden) return JSON.parse($('edit-json').value);
  const category = $('edit-category').value.trim();
  if (category) manifest.category = category;
  else delete manifest.category;
  for (const key of textFields) {
    const value = $('edit-'+key).value.trim();
    if (value || key in manifest) manifest[key] = value;
  }
  for (const key of listFields) {
    const values = $('edit-'+key).value.split(key === 'tags' ? ',' : '\n').map(value => value.trim()).filter(Boolean);
    if (values.length || key in manifest) manifest[key] = values;
  }
  const attribution = {...manifest.attribution};
  for (const key of creditFields) {
    const value = $('credit-'+key).value.trim();
    if (value) attribution[key] = value;
    else delete attribution[key];
  }
  if (Object.keys(attribution).length) manifest.attribution = attribution;
  else delete manifest.attribution;
  return manifest;
}

$('edit-project').addEventListener('click', async () => {
  const button = $('edit-project');
  button.disabled = true;
  try {
    metadataId = state.project.id;
    metadata = await request(`/api/projects/${metadataId}/metadata`);
    $('metadata-status').textContent = '';
    showMetadataFields();
    $('metadata-dialog').showModal();
  } catch (error) {
    $('global-status').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$('toggle-json').addEventListener('click', () => {
  try {
    const manifest = readMetadataFields();
    if ($('json-field').hidden) {
      $('edit-json').value = JSON.stringify(manifest, null, 2);
      $('metadata-fields').hidden = true;
      $('json-field').hidden = false;
      $('toggle-json').textContent = 'Return to project details';
      $('edit-json').focus();
    } else {
      if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest) ||
          listFields.some(key => key in manifest && !Array.isArray(manifest[key]))) {
        throw new Error('Use a project object with arrays for tags and notes.');
      }
      metadata.manifest = manifest;
      showMetadataFields();
    }
    $('metadata-status').textContent = '';
  } catch (error) {
    $('metadata-status').textContent = error.message;
  }
});

$('metadata-form').addEventListener('submit', event => {
  event.preventDefault();
  submitProjectForm(event.currentTarget, async () => {
    const manifest = readMetadataFields();
    const result = await request(`/api/projects/${metadataId}/metadata`, {
      method:'PUT', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({manifest, revision:metadata.revision})
    });
    return {id:result.manifest.id};
  });
});
window.addEventListener('popstate', openRoute);
selectTab('overview');
loadLibrary();
