/* Recipes page — Tools → Recipes (1.6.0): the household's recipe library.
 *
 * The same recipes a room cooks ("let's cook banana bread"): add one from a
 * link (the house fetches the page only then, and keeps the site's name and
 * the link), type one in, or paste Cooklang text; search, open, change,
 * delete. "Cook" opens a large-text step view for this screen; a room's own
 * cooking is by voice.
 *
 * Data sources (web/backend/api/recipes.py):
 *   * GET    /api/recipes?q=                — the library, searched
 *   * POST   /api/recipes                   — save one typed in
 *   * POST   /api/recipes/import            — {url}: add from a link
 *   * POST   /api/recipes/parse-cooklang    — {text}: fields for the editor
 *   * GET    /api/recipes/{id}              — one recipe
 *   * PATCH  /api/recipes/{id}              — change it
 *   * DELETE /api/recipes/{id}              — delete it (asks first)
 *   * GET    /api/recipes/{id}/image        — its picture (an <img>)
 *   * DELETE /api/recipes/{id}/image        — drop the picture
 *
 * Every top-level name starts with `recipes`/`Recipes` (one shared script
 * scope: domovoi/tests/test_web_script_scope.py). Recipe text is shown as
 * text, never markup: it may come from any web page. */

const RECIPES_SELECTED_KEY = 'domovoi-recipes-selected';
const recipesReadSelected = () => {
  try { const v = Number(window.localStorage.getItem(RECIPES_SELECTED_KEY)); return Number.isFinite(v) && v > 0 ? v : null; }
  catch { return null; }
};
const recipesSaveSelected = (id) => {
  try {
    if (id) window.localStorage.setItem(RECIPES_SELECTED_KEY, String(id));
    else window.localStorage.removeItem(RECIPES_SELECTED_KEY);
  } catch { /* a convenience only */ }
};

/* 4500 → "1 h 15 min"; null → null. */
const recipesDuration = (s) => {
  if (!s || s <= 0) return null;
  const h = Math.floor(s / 3600);
  const m = Math.round((s % 3600) / 60);
  if (h && m) return `${h} h ${m} min`;
  if (h) return `${h} h`;
  return `${m || 1} min`;
};
const recipesMinutes = (s) => (s && s > 0 ? String(Math.round(s / 60)) : '');
const recipesSeconds = (v) => {
  const n = Number(String(v || '').trim());
  return Number.isFinite(n) && n > 0 ? Math.round(n * 60) : null;
};

/* The server's own sentence for a refused recipe action, or the usual one. */
const recipesErrorText = (e, verb) => {
  const nested = e && e.detail && e.detail.detail;
  if (nested && typeof nested === 'object' && typeof nested.message === 'string') return nested.message;
  if (typeof nested === 'string' && e.status === 409) return nested;   // "Domovoi is set not to use the internet …"
  return mutationErrorText(e, verb, { kept: true });
};

const recipesImageUrl = (id, stamp) =>
  withDeviceToken(`${API_BASE}/api/recipes/${id}/image${stamp ? `?v=${encodeURIComponent(stamp)}` : ''}`);

/* Steps as the editor shows them: one per line, a section as "# Name". */
const recipesStepsToText = (steps) => {
  const out = [];
  let section = null;
  (steps || []).forEach((s) => {
    if (s.section && s.section !== section) out.push(`# ${s.section}`);
    section = s.section || null;
    out.push(s.text);
  });
  return out.join('\n');
};
const recipesTextToSteps = (text) => {
  const steps = [];
  let section = null;
  String(text || '').split('\n').forEach((line) => {
    const t = line.trim();
    if (!t) return;
    if (t.startsWith('#')) { section = t.replace(/^#+\s*/, '') || null; return; }
    steps.push({ text: t, section });
  });
  return steps;
};
const recipesLines = (text) => String(text || '').split('\n').map((l) => l.trim()).filter(Boolean);

/* ---- Adding ------------------------------------------------------ */
const RecipesAddBar = ({ onImported, onTypeIn, onCooklang, fire }) => {
  const [url, setUrl] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [problem, setProblem] = React.useState(null);
  const submit = async (e) => {
    if (e) e.preventDefault();
    const u = url.trim();
    if (!u || busy) return;
    setBusy(true);
    setProblem(null);
    try {
      const out = await apiPost('/api/recipes/import', { url: u });
      setUrl('');
      if (out && out.outcome === 'already') fire('that recipe is already saved');
      else fire(`added ${(out && out.recipe && out.recipe.title) || 'the recipe'}`);
      onImported(out && out.recipe);
    } catch (err) {
      if (!isAuthFailure(err)) setProblem(recipesErrorText(err, 'add'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="card recipes-add">
      <form className="recipes-add-form" onSubmit={submit}>
        <input className="recipes-inp" type="url" inputMode="url" value={url} maxLength={2000}
               placeholder="paste a recipe link (https://…)" aria-label="recipe link"
               onChange={(e) => { setUrl(e.target.value); setProblem(null); }}/>
        <Button type="submit" variant="primary" icon="link" disabled={!url.trim() || busy}>
          {busy ? 'reading the page…' : 'add from link'}
        </Button>
      </form>
      <div className="recipes-add-more">
        <Button icon="pencil" onClick={onTypeIn}>type one in</Button>
        <Button icon="file-text" onClick={onCooklang}>paste Cooklang</Button>
      </div>
      {problem && <div className="recipes-problem" role="alert">{problem}</div>}
      <div className="recipes-hint">
        Domovoi opens the page only when you add it, and keeps the site's name and link with the recipe.
      </div>
    </section>
  );
};

const RecipesCooklangDialog = ({ onCancel, onParsed, fire }) => {
  const [text, setText] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [problem, setProblem] = React.useState(null);
  const read = async () => {
    if (!text.trim() || busy) return;
    setBusy(true);
    setProblem(null);
    try {
      const out = await apiPost('/api/recipes/parse-cooklang', { text });
      onParsed(out.recipe);
    } catch (err) {
      if (!isAuthFailure(err)) setProblem(recipesErrorText(err, 'read'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="recipes-dialog-back" role="dialog" aria-modal="true" aria-label="paste Cooklang">
      <div className="card recipes-dialog">
        <div className="card-head"><div><div className="t">Paste Cooklang</div>
          <div className="s">A recipe written in Cooklang (cooklang.org): @ingredients, ~timers, one step per paragraph.</div></div></div>
        <div className="card-body padded">
          <textarea className="recipes-inp recipes-area" rows={12} value={text} autoFocus
                    aria-label="Cooklang text" placeholder={'>> title: Pancakes\n\nCrack @eggs{3} into a bowl…'}
                    onChange={(e) => setText(e.target.value)}/>
          {problem && <div className="recipes-problem" role="alert">{problem}</div>}
          <div className="recipes-dialog-actions">
            <Button onClick={onCancel}>cancel</Button>
            <Button variant="primary" disabled={!text.trim() || busy} onClick={read}>read it</Button>
          </div>
        </div>
      </div>
    </div>
  );
};

/* ---- The editor ---------------------------------------------------- */
const RecipesEditor = ({ recipe, onCancel, onSaved, fire }) => {
  const r = recipe || {};
  const [title, setTitle] = React.useState(r.title || '');
  const [servings, setServings] = React.useState(r.servings || '');
  const [prep, setPrep] = React.useState(recipesMinutes(r.prep_s));
  const [cook, setCook] = React.useState(recipesMinutes(r.cook_s));
  const [total, setTotal] = React.useState(recipesMinutes(r.total_s));
  const [ingredients, setIngredients] = React.useState((r.ingredients || []).join('\n'));
  const [steps, setSteps] = React.useState(recipesStepsToText(r.steps));
  const [description, setDescription] = React.useState(r.description || '');
  const [notes, setNotes] = React.useState(r.notes || '');
  const [sourceUrl, setSourceUrl] = React.useState(r.source_url || '');
  const [siteName, setSiteName] = React.useState(r.site_name || '');
  const [busy, setBusy] = React.useState(false);
  const [problem, setProblem] = React.useState(null);
  const save = async (e) => {
    if (e) e.preventDefault();
    if (busy) return;
    const body = {
      title: title.trim(), servings: servings.trim() || null, description: description.trim(),
      prep_s: recipesSeconds(prep), cook_s: recipesSeconds(cook), total_s: recipesSeconds(total),
      ingredients: recipesLines(ingredients), steps: recipesTextToSteps(steps), notes,
      source_url: sourceUrl.trim() || null, site_name: siteName.trim() || null,
    };
    setBusy(true);
    setProblem(null);
    try {
      const saved = r.id ? await apiPatch(`/api/recipes/${r.id}`, body) : await apiPost('/api/recipes', body);
      fire(r.id ? 'saved' : `added ${saved.title}`);
      onSaved(saved);
    } catch (err) {
      if (!isAuthFailure(err)) setProblem(recipesErrorText(err, 'save'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="card recipes-editor" onSubmit={save}>
      <div className="card-head"><div className="t">{r.id ? `Change ${r.title}` : 'New recipe'}</div></div>
      <div className="card-body padded recipes-editor-body">
        <label className="recipes-field"><span>Name</span>
          <input className="recipes-inp" value={title} maxLength={200} required autoFocus
                 onChange={(e) => setTitle(e.target.value)}/></label>
        <div className="recipes-field-row">
          <label className="recipes-field"><span>Makes</span>
            <input className="recipes-inp" value={servings} maxLength={200} placeholder="4 servings"
                   onChange={(e) => setServings(e.target.value)}/></label>
          <label className="recipes-field"><span>Prep (minutes)</span>
            <input className="recipes-inp" inputMode="numeric" value={prep} onChange={(e) => setPrep(e.target.value)}/></label>
          <label className="recipes-field"><span>Cooking (minutes)</span>
            <input className="recipes-inp" inputMode="numeric" value={cook} onChange={(e) => setCook(e.target.value)}/></label>
          <label className="recipes-field"><span>Total (minutes)</span>
            <input className="recipes-inp" inputMode="numeric" value={total} onChange={(e) => setTotal(e.target.value)}/></label>
        </div>
        <label className="recipes-field"><span>Ingredients, one per line</span>
          <textarea className="recipes-inp recipes-area" rows={8} value={ingredients}
                    onChange={(e) => setIngredients(e.target.value)}/></label>
        <label className="recipes-field"><span>Steps, one per line (a line starting with # names a part, like "# For the sauce")</span>
          <textarea className="recipes-inp recipes-area" rows={10} value={steps}
                    onChange={(e) => setSteps(e.target.value)}/></label>
        <label className="recipes-field"><span>About it</span>
          <textarea className="recipes-inp recipes-area" rows={2} value={description} maxLength={2000}
                    onChange={(e) => setDescription(e.target.value)}/></label>
        <label className="recipes-field"><span>Notes</span>
          <textarea className="recipes-inp recipes-area" rows={3} value={notes} maxLength={4000}
                    onChange={(e) => setNotes(e.target.value)}/></label>
        <div className="recipes-field-row">
          <label className="recipes-field recipes-grow"><span>Where it's from (link)</span>
            <input className="recipes-inp" type="url" value={sourceUrl} maxLength={2000}
                   onChange={(e) => setSourceUrl(e.target.value)}/></label>
          <label className="recipes-field"><span>Site name</span>
            <input className="recipes-inp" value={siteName} maxLength={200}
                   onChange={(e) => setSiteName(e.target.value)}/></label>
        </div>
        {problem && <div className="recipes-problem" role="alert">{problem}</div>}
        <div className="recipes-dialog-actions">
          <Button type="button" onClick={onCancel}>cancel</Button>
          <Button type="submit" variant="primary" disabled={!title.trim() || busy}>save</Button>
        </div>
      </div>
    </form>
  );
};

/* ---- Cooking on this screen: one step at a time, large ------------- */
const RecipesCookView = ({ recipe, onClose }) => {
  const steps = recipe.steps || [];
  const [i, setI] = React.useState(0);
  const [showIngredients, setShowIngredients] = React.useState(false);
  const closeRef = React.useRef(null);
  React.useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'ArrowRight' || e.key === ' ') { e.preventDefault(); setI((n) => Math.min(n + 1, steps.length - 1)); }
      if (e.key === 'ArrowLeft') { e.preventDefault(); setI((n) => Math.max(n - 1, 0)); }
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    if (closeRef.current) closeRef.current.focus();
    return () => window.removeEventListener('keydown', onKey);
  }, [steps.length]);
  const step = steps[i] || { text: '' };
  return (
    <div className="recipes-cook" role="dialog" aria-modal="true" aria-label={`cooking ${recipe.title}`}>
      <div className="recipes-cook-top">
        <div className="recipes-cook-title">{recipe.title}</div>
        <Button icon="list" onClick={() => setShowIngredients((v) => !v)}>
          {showIngredients ? 'hide ingredients' : 'ingredients'}</Button>
        <button ref={closeRef} type="button" className="btn btn-ghost btn-icon recipes-cook-close"
                aria-label="close" onClick={onClose}><Icon name="x" size={18}/></button>
      </div>
      {showIngredients ? (
        <ul className="recipes-cook-ingredients">
          {(recipe.ingredients || []).map((line, k) => <li key={k}>{line}</li>)}
        </ul>
      ) : (
        <div className="recipes-cook-step" aria-live="polite">
          <div className="recipes-cook-count">Step {i + 1} of {steps.length}{step.section ? ` · ${step.section}` : ''}</div>
          <div className="recipes-cook-text">{step.text}</div>
        </div>
      )}
      <div className="recipes-cook-nav">
        <Button icon="chevron-left" disabled={i === 0} onClick={() => setI(i - 1)}>back</Button>
        <Button variant="primary" disabled={i >= steps.length - 1} onClick={() => setI(i + 1)}>
          next<Icon name="chevron-right" size={14}/></Button>
      </div>
    </div>
  );
};

/* ---- One recipe ------------------------------------------------------ */
const RecipesDetail = ({ recipe, onEdit, onDelete, onCook, onBack, onDropImage }) => {
  const r = recipe;
  const times = [
    ['prep', recipesDuration(r.prep_s)], ['cooking', recipesDuration(r.cook_s)], ['total', recipesDuration(r.total_s)],
  ].filter((t) => t[1]);
  let lastSection = null;
  return (
    <section className="card recipes-detail">
      <div className="card-head recipes-detail-head">
        <div className="recipes-detail-titles">
          <button type="button" className="btn btn-ghost recipes-back" onClick={onBack}>
            <Icon name="chevron-left" size={14}/>all recipes</button>
          <div className="t">{r.title}</div>
          {(r.site_name || r.source_url) && (
            <div className="s">
              from {r.source_url
                ? <a href={r.source_url} target="_blank" rel="noopener noreferrer nofollow">{r.site_name || r.source_url}</a>
                : r.site_name}
              {r.author ? ` · by ${r.author}` : ''}
            </div>
          )}
        </div>
        <div className="recipes-detail-actions">
          <Button variant="primary" icon="chef-hat" disabled={!(r.steps || []).length} onClick={onCook}>cook</Button>
          <IconButton name="pencil" aria-label={`change ${r.title}`} title="change" onClick={onEdit}/>
          <IconButton name="trash-2" aria-label={`delete ${r.title}`} title="delete" onClick={onDelete}/>
        </div>
      </div>
      <div className="card-body padded recipes-detail-body">
        {r.has_image && (
          <figure className="recipes-figure">
            <img src={recipesImageUrl(r.id, r.updated_at)} alt="" loading="lazy"/>
            <Button icon="image-off" onClick={onDropImage}>remove picture</Button>
          </figure>
        )}
        {r.description && <p className="recipes-description">{r.description}</p>}
        {(r.servings || times.length > 0) && (
          <div className="recipes-facts">
            {r.servings && <span>makes {r.servings}</span>}
            {times.map((t) => <span key={t[0]}>{t[0]} {t[1]}</span>)}
          </div>
        )}
        <div className="recipes-columns">
          <div>
            <h3 className="recipes-h">Ingredients</h3>
            {(r.ingredients || []).length
              ? <ul className="recipes-ingredients">{r.ingredients.map((line, k) => <li key={k}>{line}</li>)}</ul>
              : <div className="recipes-quiet">none listed</div>}
          </div>
          <div>
            <h3 className="recipes-h">Steps</h3>
            <ol className="recipes-steps">
              {(r.steps || []).map((s, k) => {
                const head = s.section && s.section !== lastSection ? s.section : null;
                lastSection = s.section || null;
                return (
                  <li key={k}>
                    {head && <div className="recipes-section">{head}</div>}
                    {s.text}
                  </li>
                );
              })}
            </ol>
          </div>
        </div>
        {r.notes && (<><h3 className="recipes-h">Notes</h3><p className="recipes-notes">{r.notes}</p></>)}
        <div className="recipes-hint">
          In a room, say “let's cook {r.title}”: Domovoi reads it a step at a time. Say “next”, “repeat”,
          “what are the ingredients” or “stop cooking”.
        </div>
      </div>
    </section>
  );
};

/* ---- The library ----------------------------------------------------- */
const RecipesGrid = ({ recipes, onOpen }) => (
  <ul className="recipes-grid">
    {recipes.map((r) => (
      <li key={r.id}>
        <button type="button" className="card recipes-tile" onClick={() => onOpen(r.id)}>
          {r.has_image
            ? <img className="recipes-tile-img" src={recipesImageUrl(r.id, r.updated_at)} alt="" loading="lazy"/>
            : <div className="recipes-tile-img recipes-tile-blank" aria-hidden><Icon name="chef-hat" size={28}/></div>}
          <div className="recipes-tile-body">
            <div className="recipes-tile-title">{r.title}</div>
            <div className="recipes-tile-sub">
              {[r.site_name, recipesDuration(r.total_s), r.servings].filter(Boolean).join(' · ')
                || `${r.step_count} steps`}
            </div>
          </div>
        </button>
      </li>
    ))}
  </ul>
);

/* ---- Page ------------------------------------------------------------- */
const RecipesPage = () => {
  const [fire, toastNode] = useToast();
  const [q, setQ] = React.useState('');
  const [list, setList] = React.useState({ recipes: [], total: 0 });
  const [loading, setLoading] = React.useState(true);
  const [refused, setRefused] = React.useState(false);
  const [selectedId, setSelectedId] = React.useState(recipesReadSelected);
  const [recipe, setRecipe] = React.useState(null);
  const [editing, setEditing] = React.useState(null);      // null | {} (new) | a recipe
  const [cooklang, setCooklang] = React.useState(false);
  const [cooking, setCooking] = React.useState(false);

  const load = React.useCallback(async () => {
    try {
      const out = await apiGet(`/api/recipes${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ''}`);
      setList({ recipes: out.recipes || [], total: out.total || 0 });
      setRefused(false);
    } catch (err) {
      if (err && (err.status === 401 || err.status === 403)) setRefused(true);
    } finally {
      setLoading(false);
    }
  }, [q]);
  React.useEffect(() => { const t = setTimeout(load, q ? 250 : 0); return () => clearTimeout(t); }, [load]);

  React.useEffect(() => {
    let alive = true;
    if (!selectedId) { setRecipe(null); return undefined; }
    apiGet(`/api/recipes/${selectedId}`, { quiet: true })
      .then((r) => { if (alive) setRecipe(r); })
      .catch(() => { if (alive) { setRecipe(null); setSelectedId(null); recipesSaveSelected(null); } });
    return () => { alive = false; };
  }, [selectedId]);

  const open = (id) => { setSelectedId(id); recipesSaveSelected(id); setEditing(null); };
  const back = () => { setSelectedId(null); recipesSaveSelected(null); };

  const del = useDeleteConfirm(async (r) => {
    try {
      await apiDelete(`/api/recipes/${r.id}`);
      fire(`deleted ${r.title}`);
      back();
      load();
    } catch (err) {
      reportMutationFailure(fire, 'delete', err);
    }
  });
  const dropImage = async () => {
    if (!recipe) return;
    try {
      await apiDelete(`/api/recipes/${recipe.id}/image`);
      setRecipe(Object.assign({}, recipe, { has_image: false }));
      load();
    } catch (err) {
      reportMutationFailure(fire, 'remove picture', err);
    }
  };

  let body;
  if (editing) {
    body = (
      <RecipesEditor recipe={editing} fire={fire} onCancel={() => setEditing(null)}
                     onSaved={(saved) => { setEditing(null); setRecipe(saved); open(saved.id); load(); }}/>
    );
  } else if (selectedId && recipe) {
    body = (
      <RecipesDetail recipe={recipe} onBack={back} onEdit={() => setEditing(recipe)}
                     onCook={() => setCooking(true)} onDropImage={dropImage}
                     onDelete={() => del.request(recipe, {
                       title: `Delete ${recipe.title}?`, confirmLabel: 'Delete recipe',
                       body: <div>The recipe goes for good. This can’t be undone.</div>,
                     })}/>
    );
  } else if (refused && list.recipes.length === 0) {
    body = <PairedOnlyEmpty what="the household's recipes"/>;
  } else {
    body = (
      <>
        <RecipesAddBar fire={fire} onImported={(r) => { load(); if (r && r.id) open(r.id); }}
                       onTypeIn={() => setEditing({})} onCooklang={() => setCooklang(true)}/>
        <div className="recipes-search">
          <Icon name="search" size={14}/>
          <input className="recipes-inp" type="search" value={q} maxLength={100} placeholder="search recipes and ingredients"
                 aria-label="search recipes" onChange={(e) => setQ(e.target.value)}/>
        </div>
        {loading && list.recipes.length === 0
          ? <div className="recipes-quiet">loading recipes…</div>
          : list.recipes.length === 0
            ? (q.trim()
              ? <div className="recipes-quiet">no recipe matches “{q.trim()}”</div>
              : <Empty title="no recipes yet" sub="add one from a link, type one in, or paste Cooklang"/>)
            : <RecipesGrid recipes={list.recipes} onOpen={open}/>}
      </>
    );
  }

  return (
    <div className="page recipes-page">
      <PageHeader title="Recipes"
                  sub={list.total ? `${list.total} saved · say “let's cook …” in a room` : 'your household\'s recipes, read aloud step by step'}/>
      {body}
      {cooklang && (
        <RecipesCooklangDialog fire={fire} onCancel={() => setCooklang(false)}
                               onParsed={(r) => { setCooklang(false); setEditing(r); }}/>
      )}
      {cooking && recipe && <RecipesCookView recipe={recipe} onClose={() => setCooking(false)}/>}
      {del.node}
      {toastNode}
    </div>
  );
};

window.RecipesPage = RecipesPage;
