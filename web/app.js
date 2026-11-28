'use strict';

const $ = id => document.getElementById(id);
const state = { games: [], game: null, players: [], data: null, analyzed: null, matchup: null, modelStatus: null, bets: null, betsRefreshing: false, watchlist: [], sources: [], warnings: [], showAll: false, controllers: {}, versions: {games:0, roster:0, research:0, odds:0,matchup:0,prediction:0,model:0,bets:0} };
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const finite = value => value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value));
const num = (value, places=1) => finite(value) ? Number(value).toFixed(places) : '—';
const pct = (value, places=0) => finite(value) ? `${(Number(value)*100).toFixed(places)}%` : '—';
const price = value => finite(value) ? `${Number(value)>0?'+':''}${Number(value)}` : '—';
const safeUrl = value => { try { const u = new URL(value); return ['https:','http:'].includes(u.protocol) ? u.href : ''; } catch { return ''; } };
const todayET = () => { const parts = new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date()); return ['year','month','day'].map(k=>parts.find(p=>p.type===k).value).join('-'); };
const seasonFor = date => Number(date.slice(0,4)) + (Number(date.slice(5,7))>=10 ? 1 : 0);
function formatDate(value, options={month:'short',day:'numeric'}) { if (!value) return 'Unknown date'; const d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(value) ? value+'T12:00:00-05:00' : value); return Number.isNaN(d.getTime()) ? 'Unknown date' : new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',...options}).format(d); }
const timestamp = value => value ? formatDate(value,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})+' ET' : 'Source time unavailable';
function cancel(name) { state.controllers[name]?.abort(); state.versions[name]++; }
async function api(path, options={}) { const response=await fetch(path,options); const body=await response.json().catch(()=>({error:`HTTP ${response.status}`})); if(!response.ok) throw new Error(body.error || body.message || `Request failed (${response.status})`); return body; }
function begin(name) { cancel(name); const controller = new AbortController(); state.controllers[name]=controller; return {signal:controller.signal,version:state.versions[name]}; }
function current(name, version) { return state.versions[name]===version; }
function toast(message) { $('toast').textContent=message; $('toast').classList.remove('hidden'); clearTimeout(state.toastTimer); state.toastTimer=setTimeout(()=>$('toast').classList.add('hidden'),4500); }
function setStatus(message,error=false) { $('research-status').textContent=message; $('research-status').classList.toggle('error',error); }
function setWarnings(warnings=[]) {
  const texts=[...new Set(warnings.filter(Boolean).map(w=>typeof w==='string'?w:w.message||JSON.stringify(w)))];
  $('notice').classList.toggle('hidden',!texts.length);
  if(!texts.length){$('notice').innerHTML='';return;}
  const head=texts.slice(0,3),rest=texts.slice(3);
  $('notice').innerHTML=`<ul>${head.map(w=>`<li>${esc(w)}</li>`).join('')}</ul>`+(rest.length?`<details class="notice-more"><summary>${rest.length} more note${rest.length===1?'':'s'}</summary><ul>${rest.map(w=>`<li>${esc(w)}</li>`).join('')}</ul></details>`:'');
}
function addSources(sources=[]) { for (const raw of sources) { if (!raw || typeof raw!=='object') continue; const source={...raw,url:raw.url||raw.sourceUrl,fetchedAt:raw.fetchedAt||raw.observedAt,source:raw.source||(raw.sourceUrl?'NBA official injury report':raw.name)};const key=source.url||source.source||source.name; const index=state.sources.findIndex(s=>(s.url||s.source||s.name)===key); if(index>=0) state.sources[index]=source; else state.sources.push(source); } renderSources(); }
function renderSources() { $('source-list').innerHTML=state.sources.map(s=>{const url=safeUrl(s.url); return `<div class="source-entry">${url?`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(s.source||s.name||new URL(url).hostname)} ↗</a>`:esc(s.source||s.name||'Data source')}<small>${s.fetchedAt?'Retrieved '+esc(timestamp(s.fetchedAt)):'Retrieval time unavailable'}</small>${s.updatedAt||s.publishedAt?`<small>Source updated ${esc(timestamp(s.updatedAt||s.publishedAt))}</small>`:''}${s.stale?'<small class="stale">STALE CACHE — refresh could not be verified</small>':''}${s.error?`<small class="stale">${esc(s.error)}</small>`:''}</div>`;}).join(''); }
function resetResearch() { cancel('research'); $('analyze').innerHTML='Analyze prop <span aria-hidden="true">↗</span>'; state.data=null;state.analyzed=null; $('research-results').classList.add('hidden');$('research-empty').classList.remove('hidden');$('context-content').innerHTML='<p class="muted small">Analyze a player to load opponent defense, rest, and possible matchups.</p>';$('injuries').innerHTML='<p class="muted small">Availability will load with your research.</p>';$('news').innerHTML='';setStatus('');$('analyze').disabled=!$('player').value||!state.game; }

async function loadGames({preserve=true}={}) {
  const req=begin('games');const date=$('game-date').value;
  $('schedule-status').textContent='Refreshing schedule…';
  if(!state.games.length) $('games').innerHTML='<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>';
  try {
    const data=await api('/api/games?'+new URLSearchParams({date}),{signal:req.signal}); if(!current('games',req.version)) return;
    state.games=data.games||[]; state.warnings=data.warnings||[]; addSources(data.sources); setWarnings([...state.warnings,...(state.matchup?.warnings||[]),...(state.data?.warnings||[]),...(state.data?.analysis?.warnings||[]),...(state.data?.context?.warnings||[])]);
    if(state.game && preserve) { const updated=state.games.find(g=>String(g.id)===String(state.game.id)); if(updated) state.game=updated; else clearSelection(); }
    $('games-count').textContent=`${state.games.length} GAME${state.games.length===1?'':'S'}`;
    const scheduleSource=(data.sources||[]).find(s=>s.fetchedAt); $('schedule-status').textContent=scheduleSource?`${scheduleSource.stale||scheduleSource.error?'Stale cache · ':'Source fetched '}${formatDate(scheduleSource.fetchedAt,{hour:'numeric',minute:'2-digit'})} ET`:'Source retrieval time unavailable';
    renderGames(); if(!state.game && state.games.length) await selectGame(state.games[0]);
    $('last-refresh').textContent='Schedule refreshes every 60 seconds while visible.';
  } catch(error) { if(error.name==='AbortError') return; $('schedule-status').textContent='Schedule unavailable';if(!state.games.length)$('games').innerHTML=`<div class="empty-slate">Unable to load the schedule. ${esc(error.message)}<br>Try Refresh in a moment.</div>`;setWarnings([error.message]); }
}
function clearSelection() {cancel('roster');cancel('odds');cancel('matchup');cancel('prediction');state.game=null;state.players=[];state.matchup=null;$('game-matchup').classList.add('hidden');$('team').innerHTML='<option value="">Select a game</option>';$('team').disabled=true;$('player').innerHTML='<option value="">Select a team</option>';$('player').disabled=true;$('player-search').disabled=true;$('load-odds').disabled=true;$('load-prediction').disabled=true;resetResearch();}
function renderGames() {
  if(!state.games.length) { $('games').innerHTML='<div class="empty-slate">No NBA games were returned for this date. Try another date; the provider may not yet have published this schedule.</div>';return; }
  $('games').innerHTML=state.games.map(g=>{ const live=g.state==='in';const finished=g.state==='post';const selected=String(g.id)===String(state.game?.id);return `<button class="game-card${selected?' selected':''}" data-game="${esc(g.id)}" aria-pressed="${selected}"><div class="game-card-top"><span>${esc(formatDate(g.date,{hour:'numeric',minute:'2-digit'}))} ET</span><span class="game-state ${live?'live':''}">${esc(live?'LIVE':finished?'FINAL':'SCHEDULED')}</span></div>${[g.away,g.home].map(t=>`<div class="game-team"><span class="team-monogram">${esc(t.abbreviation||'NBA')}</span><span>${esc(t.abbreviation||t.name)}</span><span class="game-score">${(live||finished)&&finite(t.score)?esc(t.score):'—'}</span></div>`).join('')}</button>`;}).join('');
  $('games').querySelectorAll('[data-game]').forEach(button=>button.addEventListener('click',()=>selectGame(state.games.find(g=>String(g.id)===button.dataset.game))));
}
async function selectGame(game,{teamId,playerId}={}) {
  if(!game) return;resetResearch();cancel('odds');cancel('prediction');state.game=game;state.sources=[];state.matchup=null;renderSources();renderGames();
  $('team').innerHTML=[game.away,game.home].map(t=>`<option value="${esc(t.id)}">${esc(t.name||t.abbreviation)}</option>`).join('');$('team').disabled=false;if(teamId)$('team').value=String(teamId);
  $('load-odds').disabled=false;$('load-prediction').disabled=false;$('prediction-content').innerHTML='';$('odds-content').innerHTML='<p class="tiny-note">On-demand prices for the selected game. The API may not cover every book or market.</p>';
  loadMatchup(); await loadRoster(playerId);
}
async function loadRoster(playerId) {
  const req=begin('roster');resetResearch();$('player-search').value='';$('player-search').disabled=true;$('player').disabled=true;$('player').innerHTML='<option value="">Loading roster…</option>';$('analyze').disabled=true;
  try { const data=await api('/api/roster?'+new URLSearchParams({team:$('team').value}),{signal:req.signal});if(!current('roster',req.version))return;state.players=(data.players||[]).slice().sort((a,b)=>a.name.localeCompare(b.name));addSources(data.sources);setWarnings([...state.warnings,...(data.warnings||[])]);$('player-search').disabled=!state.players.length;renderPlayerOptions(playerId); }
  catch(error){if(error.name==='AbortError')return;$('player').innerHTML='<option value="">Roster unavailable</option>';setStatus(error.message,true);}
}
function renderPlayerOptions(playerId) { const selected=playerId||$('player').value;const query=$('player-search').value.trim().toLowerCase();const players=state.players.filter(p=>p.name.toLowerCase().includes(query));$('player').innerHTML=players.length?players.map(p=>`<option value="${esc(p.id)}">${esc(p.name)}${p.position?' · '+esc(p.position):''}</option>`).join(''):'<option value="">No matching players</option>';if(players.some(p=>String(p.id)===String(selected)))$('player').value=String(selected);$('player').disabled=!players.length;$('analyze').disabled=!players.length||!state.game; }
function inputs() {const teamId=$('team').value;const opponent=String(state.game?.home.id)===teamId?state.game.away:state.game?.home;return {playerId:$('player').value,playerName:state.players.find(p=>String(p.id)===$('player').value)?.name||'',gameId:String(state.game?.id||''),teamId,opponentId:String(opponent?.id||''),date:$('game-date').value,side:$('side').value||'over',line:Number($('line').value),odds:Number($('odds').value),oppositeOdds:$('opposite-odds').value?Number($('opposite-odds').value):null,minutes:$('minutes').value?Number($('minutes').value):null};}
async function research({quiet=false}={}) {
  if(!state.game||!$('player').value)return;
  if(!$('research-form').reportValidity())return;
  const snapshot=inputs();if(Math.abs(snapshot.odds)<100){setStatus('Enter valid American odds: +100 or higher, or −100 or lower.',true);return;}
  if(snapshot.oppositeOdds!==null&&Math.abs(snapshot.oppositeOdds)<100){setStatus('Opposite side odds must be +100 or higher, or −100 or lower.',true);return;}
  const req=begin('research');$('analyze').disabled=true;$('analyze').textContent=quiet?'Refreshing…':'Gathering context…';setStatus(quiet?'Refreshing the selected research…':'Loading game logs, injury reports, and opponent context. First load can take a moment.');
  const query={player:snapshot.playerId,game:snapshot.gameId,team:snapshot.teamId,opponent:snapshot.opponentId,date:snapshot.date,season:seasonFor(snapshot.date),side:snapshot.side,line:snapshot.line,odds:snapshot.odds};if(snapshot.oppositeOdds!==null)query.oppositeOdds=snapshot.oppositeOdds;if(snapshot.minutes!==null)query.minutes=snapshot.minutes;
  try {const data=await api('/api/research?'+new URLSearchParams(query),{signal:req.signal});if(!current('research',req.version))return;state.data=data;state.analyzed=snapshot;state.showAll=false;renderResearch();addSources([...(data.sources||[]),...(data.context?.sources||[])]);setWarnings([...state.warnings,...(data.warnings||[]),...(data.analysis?.warnings||[]),...(data.context?.warnings||[])]);setStatus('Research retrieved '+timestamp(new Date().toISOString())+'. Source timestamps and gaps appear below.');}
  catch(error){if(error.name==='AbortError')return;setStatus('Research could not be refreshed: '+error.message,true);if(state.data)setWarnings(['The displayed research is from the previous successful fetch. '+error.message]);}
  finally{if(current('research',req.version)){$('analyze').disabled=false;$('analyze').innerHTML='Analyze prop <span aria-hidden="true">↗</span>';}}
}
function renderResearch() {
  const data=state.data;const {analysis={},player={}}=data;const snap=state.analyzed;const window=analysis.windows?.last10||{};
  const sideLabel=snap.side==='under'?'Under':'Over';
  const hitCount=snap.side==='under'?window.under:window.over;
  const sideHitRate=finite(window.games)&&Number(window.games)>0&&finite(hitCount)?Number(hitCount)/Number(window.games):null;
  $('research-empty').classList.add('hidden');$('research-results').classList.remove('hidden');$('player-name').textContent=player.name||snap.playerName;
  $('player-meta').textContent=[player.teamName||state.players.find(p=>String(p.id)===snap.playerId)?.teamName,player.position].filter(Boolean).join(' · ')||'PLAYER RESEARCH';
  $('analyzed-line').textContent=`${sideLabel} ${snap.line} threes · ${price(snap.odds)} · ${formatDate(snap.date)} · ${analysis.sampleSize||0} games in sample`;
  const image=safeUrl(player.headshot||state.players.find(p=>String(p.id)===snap.playerId)?.headshot);$('player-avatar').innerHTML=image?`<img src="${esc(image)}" alt="" referrerpolicy="no-referrer">`:esc((player.name||snap.playerName).split(' ').map(n=>n[0]).slice(0,2).join(''));
  $('stat-cards').innerHTML=[{label:'Threes made',value:num(window.threes),detail:'LAST 10 AVERAGE',featured:true},{label:'3-point attempts',value:num(window.attempts),detail:'LAST 10 AVERAGE'},{label:'Minutes played',value:num(window.minutes),detail:'LAST 10 AVERAGE'},{label:`${sideLabel} ${snap.line} hit rate`,value:pct(sideHitRate),detail:`${hitCount??'—'} OF ${window.games??'—'} GAMES`}].map(v=>`<div class="stat-card${v.featured?' featured':''}"><div class="stat-label">${esc(v.label)}</div><div class="stat-value">${esc(v.value)}</div><div class="stat-detail">${esc(v.detail)}</div></div>`).join('');
  renderChart();renderWindows();renderProjection();renderContextualProjection();renderRotationContext();renderLog();renderContext();
}
function orderedGames() {return (state.data?.games||[]).slice().sort((a,b)=>new Date(b.date)-new Date(a.date));}
function renderChart() {
  const games=orderedGames().slice(0,15).reverse();const line=state.analyzed.line;const max=Math.max(line+1,1,...games.map(g=>Number(g.fg3m)||0));
  $('chart-subtitle').textContent=`Last ${games.length} appearances · dashed line at ${line} 3PM`;
  $('form-chart').setAttribute('aria-label',`Three-pointers made in last ${games.length} games. ${games.map(g=>`${g.opponent}: ${g.fg3m??'unknown'}`).join('; ')}. Prop line ${line}.`);
  $('form-chart').innerHTML=games.length?`<div class="plot-area"><div class="chart-threshold" style="bottom:${line/max*100}%"><span>${esc(line)}</span></div>${games.map(g=>`<div class="chart-bar-wrap" title="${esc(formatDate(g.date)+' · '+g.opponent+' · '+num(g.fg3m,0)+' threes · '+num(g.minutes)+' minutes')}"><div class="chart-bar${finite(g.fg3m)&&g.fg3m>line?' over':''}" style="height:${finite(g.fg3m)?Math.max(1,g.fg3m/max*100):1}%"><span class="bar-value">${num(g.fg3m,0)}</span></div><span class="bar-opponent">${esc(g.opponent||formatDate(g.date,{month:'numeric',day:'numeric'}))}</span></div>`).join('')}</div>`:'<p class="muted small">No completed player game logs are available for this sample.</p>';
  const streak=state.data.analysis?.streak;$('streak').innerHTML=`<span>${streak?.count?`${esc(streak.count)}-game ${esc(streak.direction||'')} streak at this line`:'No streak available'}</span><span>Historical outcomes, not forecast probability</span>`;
}
function sampleRow(label,w={}) {return `<div class="data-row"><span class="data-row-label">${esc(label)}<span class="muted"> · ${w.games??0} G</span></span><span class="data-row-value">${pct(w.hitRate)} over <small>${num(w.threes)} 3PM</small><span class="hit-bar"><span style="width:${finite(w.hitRate)?Math.max(0,Math.min(100,w.hitRate*100)):0}%"></span></span></span></div>`;}
function renderWindows() {const analysis=state.data.analysis||{};$('windows').innerHTML=[['Last 5','last5'],['Last 10','last10'],['Last 20','last20'],['Season sample','season']].map(([label,key])=>sampleRow(label,analysis.windows?.[key])).join('');$('splits').innerHTML=[['Home','home'],['Away','away'],['vs this opponent','vsOpponent']].map(([label,key])=>sampleRow(label,analysis.splits?.[key])).join('')+'<p class="tiny-note">Small samples can be noisy. Pushes are not counted as over hits.</p>';}
function renderProjection() {
  const p=state.data.analysis?.projection;
  $('track-pick').disabled=!state.analyzed||!state.game;
  if(!p){$('projection-model-name').textContent='Current model estimate';$('projection').innerHTML='<p class="muted small">Not enough valid data for a projection.</p>';return;}
  $('projection-model-name').textContent=p.label||p.modelName||'Minutes × volume × shooting';
  const side=p.side||state.analyzed?.side||'over';
  const sideLabel=side==='under'?'Under':'Over';
  const otherLabel=side==='under'?'Over':'Under';
  const otherProb=side==='under'?p.overProbability:p.underProbability;
  const sideProb=finite(p.sideProbability)?p.sideProbability:p.overProbability;
  const equation=finite(p.attemptsPerMinute)&&finite(p.shootingPct)?`${num(p.expectedMinutes)} min × ${num(p.attemptsPerMinute,3)} attempts/min × ${pct(p.shootingPct,1)} shooting`:`${num(p.expectedMinutes)} projected minutes · ${esc(p.distribution||'Count')} distribution`;
  const noVigMarkup=finite(p.noVigProbability)?`<span>No-vig fair <strong>${pct(p.noVigProbability,1)}</strong></span><span>Market hold <strong>${pct(p.marketHold,1)}</strong></span><span>Model vs market <strong>${finite(p.modelVsMarket)?(p.modelVsMarket>0?'+':'')+(p.modelVsMarket*100).toFixed(1)+' pp':'—'}</strong></span>`:'';
  $('projection').innerHTML=`<div class="projection-grid"><div class="projection-metric"><div class="stat-label">Expected threes</div><div class="stat-value">${num(p.expectedThrees,2)}</div></div><div class="projection-metric"><div class="stat-label">Model ${sideLabel.toLowerCase()} probability</div><div class="stat-value">${pct(sideProb,1)}</div></div><div class="projection-metric"><div class="stat-label">Price break-even</div><div class="stat-value">${pct(p.impliedProbability,1)}</div></div></div><div class="projection-equation">${equation}</div><div class="baseline-comparison"><span>${otherLabel} <strong>${pct(otherProb,1)}</strong></span><span>Push <strong>${pct(p.pushProbability,1)}</strong></span><span>Model-price difference <strong>${finite(p.modelEdge)?(p.modelEdge>0?'+':'')+(p.modelEdge*100).toFixed(1)+' pp':'—'}</strong></span>${noVigMarkup}</div><p class="tiny-note">${esc(p.method||'Minutes and attempt-volume baseline.')} Price break-even and difference exclude pushes.</p>`;
}
function rotationDate(value) {return value?(/^\d{4}-\d{2}-\d{2}$/.test(String(value))?formatDate(value,{year:'numeric',month:'short',day:'numeric'}):timestamp(value)):'Unavailable';}
function rotationStat(value,sample) {return `${num(value)}<small>n=${num(sample,0)}</small>`;}
function rotationSummaryTable(rows,caption) {
  return `<div class="table-scroll"><table class="rotation-stats-table"><caption class="sr-only">${esc(caption)}</caption><thead><tr><th>Whole-game condition</th><th>Games</th><th>MIN avg</th><th>3PM avg</th><th>3PA avg</th><th>PTS avg</th></tr></thead><tbody>${rows.map(([label,summary])=>{const s=summary||{};return `<tr><td>${esc(label)}</td><td>${num(s.games,0)}</td><td>${rotationStat(s.avgMinutes,s.samples?.minutes)}</td><td>${rotationStat(s.avg3pm,s.samples?.fg3m)}</td><td>${rotationStat(s.avg3pa,s.samples?.fg3a)}</td><td>${rotationStat(s.avgPoints,s.samples?.points)}</td></tr>`;}).join('')}</tbody></table></div>`;
}
function rotationRoleTable(roles,label) {
  return `<div class="table-scroll"><table class="rotation-role-table"><caption class="sr-only">${esc(label)} prior rotation roles</caption><thead><tr><th>Player / latest team game</th><th>Played</th><th>Starts / known</th><th>MIN avg</th><th>Last 5 / prior 5 team games</th><th>3PA / 36</th></tr></thead><tbody>${roles.map(r=>{
    const rawStatus=String(r.lastGameStatus||'unknown');
    const lastRole=r.lastGameStarted===true?'Started':r.lastGameStarted===false?'Bench':/dnp|did.?not.?play/i.test(rawStatus)?'Explicit DNP':rawStatus==='played'?'Played; start unknown':'Participation unknown';
    const recent=finite(r.lastGameMinutes)?` · ${num(r.lastGameMinutes)} MIN`:'';
    const change=finite(r.minutesChange)?`${r.minutesChange>0?'+':''}${num(r.minutesChange)} MIN change`:'Change unavailable';
    const selected=String(r.id)===String(state.analyzed?.playerId);
    return `<tr${selected?' class="rotation-selected-player"':''}><td><strong>${esc(r.name||r.id||'Unknown player')}</strong><small>${esc(lastRole+recent)}</small></td><td>${num(r.appearances,0)}</td><td>${num(r.starts,0)} / ${num(r.knownStarts,0)}</td><td>${rotationStat(r.avgMinutes,r.minutesSamples)}</td><td><span>${num(r.last5Minutes)} <small class="rotation-inline-sample">(${num(r.last5Appearances,0)})</small> / ${num(r.previous5Minutes)} <small class="rotation-inline-sample">(${num(r.previous5Appearances,0)})</small></span><small>${esc(change)}</small></td><td>${rotationStat(r.fg3aPer36,r.fg3aSamples)}</td></tr>`;
  }).join('')}</tbody></table></div>`;
}
function rotationTeamMarkup(team,side) {
  const t=team||{},roles=Array.isArray(t.roles)?t.roles:[];
  const mode=t.rosterFilter?.mode;
  const filterNote=mode==='current_roster'?`Filtered to the current roster (${num(t.rosterFilter?.count,0)} players). Names reflect current membership, including when viewing a historical date.`:mode==='historical_unfiltered'?'Historical participants are shown without a current-roster filter.':mode==='unavailable'?'The current roster is unavailable; filtered rotation rows are withheld.':'Roster-filter coverage was not reported.';
  const main=roles.slice(0,6),extra=roles.slice(6);
  return `<section class="rotation-team-block"><div class="rotation-team-heading"><div><span class="eyebrow">${esc(side)}</span><h3>${esc(t.name||'Team unavailable')}</h3></div><span class="subtle-pill">${num(t.games,0)} team games</span></div><p class="tiny-note">${esc(rotationDate(t.fromDate))} – ${esc(rotationDate(t.throughDate))}</p>${main.length?rotationRoleTable(main,t.name||side):`<p class="rotation-empty">${mode==='unavailable'?'Rotation rows withheld because roster membership could not be checked.':'No eligible rotation rows were returned for this window.'}</p>`}${extra.length?`<details class="rotation-more"><summary>Show ${extra.length} more rotation players</summary>${rotationRoleTable(extra,t.name||side)}</details>`:''}<p class="tiny-note">${esc(filterNote)}</p></section>`;
}
function rotationCoverageMarkup(coverage) {
  const c=coverage||{},excluded=c.excludedGames||{};
  const checks=[['Requested team-game window',c.requestedTeamGames],['Own team games available',c.teamGames],['Opponent games available',c.opponentGames],['Selected-player appearance limit',c.selectedPlayerWindow],['Team games scanned for selected player',c.selectedPlayerGamesChecked],['Selected-player played appearances',c.selectedPlayerAppearances],['Selected-player explicit DNPs',c.selectedPlayerExplicitDnpGames],['Selected-player unknown participation',c.selectedPlayerUnknownGames],['Played appearances with unknown starts',c.selectedPlayerUnknownStarts]];
  const scope=[['Other season','otherSeason'],['On/after target day','onOrAfterTarget'],['Target game','targetGame'],['Non-regular competition','nonRegular']];
  const quality=[['Non-NBA club identities','nonClubTeams'],['Duplicate records','duplicateRecords'],['Conflicting game IDs','conflictingDuplicateIds'],['Failed source-quality checks','qualityInvalid'],['Incomplete games','incomplete'],['Invalid dates','invalidDate'],['Invalid records','invalidRecord']];
  const entries=list=>list.map(([label,value])=>`<div><dt>${esc(label)}</dt><dd>${num(value,0)}</dd></div>`).join('');
  const completeness=value=>value===true?'Yes':value===false?'No':'Unknown';
  return `<details class="rotation-coverage-details"><summary>Source coverage & excluded games</summary><dl class="rotation-coverage-grid">${entries(checks)}<div><dt>Archive complete</dt><dd>${completeness(c.archiveComplete)}</dd></div><div><dt>Archive current through target</dt><dd>${completeness(c.archiveCurrentThroughTarget)}</dd></div></dl><div class="rotation-exclusions"><div><h4>Expected scope exclusions</h4><dl>${entries(scope.map(([label,key])=>[label,excluded[key]]))}</dl></div><div><h4>Source identity & quality exclusions</h4><dl>${entries(quality.map(([label,key])=>[label,excluded[key]]))}</dl></div></div><p class="tiny-note">Scope exclusions are kept separate from incomplete, duplicate, or invalid source records. Counts describe source filtering, not additional player outcomes.</p></details>`;
}
function renderRotationContext() {
  const c=state.data?.rotationContext,container=$('rotation-context-content');
  if(!c){container.innerHTML='<p class="muted small">Rotation context was not returned for this research. Refresh after the prior team box scores are available.</p>';return;}
  const player=c.player||{},coverage=c.coverage||{},splits=player.startedVsBench||{},teammates=Array.isArray(player.teammates)?player.teammates.slice(0,8):[];
  const stale=(c.sources||[]).some(source=>source?.stale);
  const freshness=`<div class="rotation-freshness"><span>Selected date <strong>${esc(rotationDate(c.asOf))}</strong></span><span>Latest game included <strong>${esc(rotationDate(c.featureThroughDate))}</strong></span><span>Archive as of <strong>${esc(rotationDate(c.contextAsOf))}</strong></span></div>`;
  const warnings=[...(c.warnings||[])];if(stale&&!warnings.some(w=>/stale|refresh/i.test(String(w))))warnings.push('Some rotation sources are stale cached responses; see Data & freshness for retrieval details.');
  const warningMarkup=warnings.map(w=>`<p class="rotation-warning">${esc(typeof w==='string'?w:w.message||JSON.stringify(w))}</p>`).join('');
  if(c.status==='unavailable'){container.innerHTML=`<p class="muted small">${esc(c.message||'Prior same-season rotation data is unavailable for this selection.')}</p>${freshness}${warningMarkup}${rotationCoverageMarkup(coverage)}`;addSources(c.sources||[]);return;}
  const roleIntro=`<p class="rotation-intro">Recent played appearances and recorded starts. These are historical roles; upcoming starters have not been confirmed.</p>${c.status==='partial'?'<span class="warning-pill rotation-partial">Partial source coverage</span>':''}`;
  const playerName=player.name||state.data?.player?.name||state.analyzed?.playerName||'Selected player';
  const teammateMarkup=teammates.length?teammates.map(teammate=>{
    const played=teammate.played||{},dnp=teammate.didNotPlay||{},unknown=teammate.unknown||{};
    const dates=[played,dnp,unknown].flatMap(s=>[s.fromDate,s.throughDate]).filter(Boolean).sort();
    return `<details class="rotation-teammate"><summary><span class="rotation-teammate-name">${esc(teammate.name||teammate.id||'Unknown teammate')}</span><span class="rotation-teammate-counts">${num(played.games,0)} played · ${num(dnp.games,0)} explicit DNP · ${num(unknown.games,0)} unknown</span></summary><p class="tiny-note">${esc(playerName)}’s averages in games grouped by this teammate’s participation.${dates.length?' '+esc(rotationDate(dates[0]))+' – '+esc(rotationDate(dates[dates.length-1]))+'.':''}</p>${rotationSummaryTable([['Teammate played',played],['Teammate explicit DNP',dnp],['Teammate unknown',unknown]],`${playerName} averages by ${teammate.name||'teammate'} participation`)}<p class="tiny-note">Only explicit DNP records enter the DNP group. Unknown participation is excluded from the played/DNP comparison and shown separately. n denotes available records for each statistic.</p></details>`;
  }).join(''):'<p class="rotation-empty">No teammate comparisons are available in this selected-player window.</p>';
  container.innerHTML=`${roleIntro}<div class="rotation-team-grid">${rotationTeamMarkup(c.team,'Player’s team')}${rotationTeamMarkup(c.opponent,'Opponent')}</div><p class="tiny-note">Played = observed appearances in the team-game window. Starts / known excludes unreported starter flags. Last 5 / prior 5 refers to the latest five and preceding five team games. Each average uses only played appearances, with counts in parentheses; n is the available record count for each statistic. Minute changes are descriptive.</p><section class="rotation-player-splits"><div class="rotation-subheading"><h3>${esc(playerName)} · starts & bench</h3><span>${num(player.appearances,0)} current-team appearances</span></div>${rotationSummaryTable([['Started',splits.starter],['Bench',splits.bench],['Starting status unknown',splits.unknown]],`${playerName} averages by historical starting status`)}<p class="tiny-note">Scanned ${num(coverage.selectedPlayerGamesChecked,0)} prior current-team games: ${num(coverage.selectedPlayerAppearances,0)} played, ${num(coverage.selectedPlayerExplicitDnpGames,0)} explicit DNP, and ${num(coverage.selectedPlayerUnknownGames,0)} with unknown participation. DNP and unknown participation are excluded from these played-appearance averages; ${num(coverage.selectedPlayerUnknownStarts,0)} unknown starter flags remain a separate group.</p></section><section class="rotation-teammates"><div class="rotation-subheading"><h3>Teammate participation comparisons</h3><span>Up to ${num(coverage.selectedPlayerWindow,0)} player appearances</span></div><p class="tiny-note rotation-comparison-note">These are whole-game associations. Opponents, dates, and roles can differ between groups; a DNP does not identify its cause.</p>${teammateMarkup}</section>${freshness}${warningMarkup}${rotationCoverageMarkup(coverage)}`;
  addSources(c.sources||[]);
}
function renderLog() {const all=orderedGames();const games=state.showAll?all:all.slice(0,10);$('toggle-log').textContent=state.showAll?'Show last 10':`Show all (${all.length})`;$('game-log').innerHTML=games.map(g=>{const result=!finite(g.fg3m)?null:g.fg3m>state.analyzed.line?'Over':g.fg3m<state.analyzed.line?'Under':'Push';return `<tr><td>${esc(formatDate(g.date))}</td><td>${g.home===true?'vs ':g.home===false?'@ ':''}${esc(g.opponent||'—')}</td><td>${num(g.minutes)}</td><td><strong>${num(g.fg3m,0)}</strong></td><td>${num(g.fg3a,0)}</td><td>${num(g.points,0)}</td><td>${num(g.rebounds,0)}</td><td>${num(g.assists,0)}</td><td>${result?`<span class="result-chip ${result.toLowerCase()}">${result.toUpperCase()}</span>`:'—'}</td></tr>`;}).join('')||'<tr><td colspan="9">No completed game logs available.</td></tr>';}
function renderContext() {
  const c=state.data.context||{};const o=c.opponent||{};const r=c.rest||{};
  const opponent=String(state.game.home.id)===state.analyzed.teamId?state.game.away:state.game.home;
  const restLabel=(days,b2b)=>finite(days)?`${num(days,0)} rest day${Number(days)===1?'':'s'}${b2b?'<span class="b2b-badge">B2B</span>':''}`:b2b===true?'<span class="b2b-badge">B2B</span>':'Unknown';
  $('context-content').innerHTML=`<div class="context-subtitle">OPPONENT DEFENSE</div><div class="context-team">${esc(o.name||opponent.name||'Opponent')}</div><p class="muted small">${o.sampleSize?`${esc(o.sampleSize)} completed games${o.window?' · '+esc(o.window):''}`:'Defensive sample unavailable'}</p><div class="opponent-metrics">${[['3PM allowed',num(o.fg3mAllowed)],['3PA allowed',num(o.fg3aAllowed)],['Opp. 3P%',finite(o.fg3PctAllowed)?num(o.fg3PctAllowed,1)+'%':'—'],['Points allowed',num(o.pointsAllowed)]].map(([label,value])=>`<div class="opponent-metric"><div class="stat-label">${label}</div><div class="stat-value">${value}</div></div>`).join('')}</div><div class="context-subtitle">SCHEDULE & REST</div><div class="rest-row"><span>Player’s team</span><span class="rest-value">${restLabel(r.teamDays,r.teamBackToBack)}</span></div><div class="rest-row"><span>Opponent</span><span class="rest-value">${restLabel(r.opponentDays,r.opponentBackToBack)}</span></div><p class="tiny-note">Rest days are full calendar days between team games, in Eastern time.</p><div class="context-subtitle">POSSIBLE DEFENSIVE MATCHUPS</div>${c.defenders?.length?c.defenders.slice(0,7).map(d=>`<div class="defender-row"><span>${esc(d.name)}</span><span>${esc([d.position,d.status].filter(Boolean).join(' · '))}</span></div>`).join(''):'<p class="muted small">No matchup candidates available.</p>'}<p class="tiny-note">${esc(c.lineupNote||'Roster candidates only. Primary defenders and coverage schemes are not confirmed; switches can change assignments.')}</p>`;
  $('injuries').innerHTML=c.injuries?.length?c.injuries.map(i=>`<div class="injury-row"><div class="injury-header"><span>${esc(i.player)}</span><span class="injury-status${/out|inactive/i.test(i.status||'')?' out':''}">${esc(i.status||'Unknown')}</span></div><div class="injury-detail">${esc([i.team,i.detail].filter(Boolean).join(' · '))}</div><div class="injury-time">${i.updatedAt?'Source updated '+esc(timestamp(i.updatedAt)):'Source update time not provided'}</div></div>`).join(''):'<p class="muted small">No injury entries were returned. This does not confirm that every player is healthy or available.</p>';
  $('news').innerHTML=c.news?.length?'<div class="context-subtitle">LATEST COVERAGE</div>'+c.news.slice(0,5).map(n=>{const url=safeUrl(n.url);return url?`<a class="news-item" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(n.title)} ↗<span>${esc(timestamp(n.publishedAt))}</span></a>`:`<div class="news-item">${esc(n.title)}<span>${esc(timestamp(n.publishedAt))}</span></div>`;}).join(''):'';
  const official=safeUrl(c.officialInjuryReportUrl);if(official)$('injuries').insertAdjacentHTML('beforeend',`<a class="official-report" href="${esc(official)}" target="_blank" rel="noopener noreferrer">Verify official NBA injury report ↗</a>`);
  if(state.analyzed.date!==todayET())$('injuries').insertAdjacentHTML('afterbegin','<p class="notice small">Availability and news reflect the provider’s current feed, not an archived report for this game date.</p>');
}
async function loadMatchup() {
  if(!state.game)return;const req=begin('matchup');const game=state.game;
  $('game-matchup').classList.remove('hidden');$('matchup-title').textContent=`${game.away.name} at ${game.home.name}`;$('matchup-content').innerHTML='<p class="muted small">Loading recent scoring, defense, and schedule context…</p>';
  try {const data=await api('/api/matchup?'+new URLSearchParams({game:game.id,date:$('game-date').value}),{signal:req.signal});if(!current('matchup',req.version))return;state.matchup=data;addSources(data.sources);const home=data.home||{},away=data.away||{};
    const signed=value=>finite(value)?`${value>0?'+':''}${num(value)}`:'—';
    const record=t=>t.sampleSize?`${t.wins??'—'}–${t.losses??'—'}`:'—';
    const rest=t=>finite(t.restDays)?`${num(t.restDays,0)}${t.backToBack?' · B2B':''}`:'—';
    const stats=[['Recent record',record(away),record(home)],['Points / game',num(away.pointsFor),num(home.pointsFor)],['Allowed / game',num(away.pointsAgainst),num(home.pointsAgainst)],['Scoring margin',signed(away.margin),signed(home.margin)],['Game total avg.',num(away.totalPoints),num(home.totalPoints)],['Threes / game',num(away.fg3m),num(home.fg3m)],['Rest days',rest(away),rest(home)],['Games in 4 days',num(away.gamesIn4Days,0),num(home.gamesIn4Days,0)]];
    $('matchup-content').innerHTML=`<div class="matchup-comparison"><div class="matchup-team away"><span>AWAY</span><strong>${esc(game.away.abbreviation||away.name)}</strong><small>${away.sampleSize??0} recent games</small></div><div class="matchup-grid">${stats.map(([label,a,h])=>`<div class="matchup-stat"><strong>${esc(a)}</strong><span>${esc(label)}</span><strong>${esc(h)}</strong></div>`).join('')}</div><div class="matchup-team home"><span>HOME</span><strong>${esc(game.home.abbreviation||home.name)}</strong><small>${home.sampleSize??0} recent games</small></div></div><p class="tiny-note">Recent results before the selected game date. Team averages are descriptive; they are not an adjusted spread or total prediction.</p>`;
    if(data.gameProjection){$('matchup-content').insertAdjacentHTML('beforeend',gameProjectionMarkup(data.gameProjection,game));addSources(data.gameProjection.sources||[]);}
    setWarnings([...state.warnings,...(data.warnings||[]),...(state.data?.warnings||[])]);
  }catch(error){if(error.name==='AbortError')return;$('matchup-content').innerHTML=`<p class="muted small">Game context unavailable: ${esc(error.message)}</p>`;}
}
function gameProjectionMarkup(p,game) {
  if(!p.available)return `<p class="tiny-note">${esc((p.warnings||[]).join(' '))}</p>`;
  const margin=value=>finite(value)?`${value>0?'+':''}${num(value,1)}`:'—';
  const reference=key=>p.evidence?.[key]?.reference;
  return `<div class="minutes-study"><div><span class="eyebrow">GAME MODEL EXPERIMENT</span><strong>Margin & total research</strong><p class="tiny-note">Home margin = ${esc(game.home.abbreviation)} points minus ${esc(game.away.abbreviation)} points.</p></div><span class="warning-pill">No proven improvement</span></div><div class="table-scroll"><table class="model-table"><thead><tr><th>Estimate</th><th>Home margin</th><th>Game total</th><th>${esc(game.away.abbreviation)} points</th><th>${esc(game.home.abbreviation)} points</th></tr></thead><tbody>${[['Recent-form baseline',p.baseline],['Experimental context',p.experimental]].map(([name,v])=>`<tr><td>${name}</td><td>${margin(v.margin)}</td><td>${num(v.total,1)}</td><td>${num(v.awayPoints,1)}</td><td>${num(v.homePoints,1)}</td></tr>`).join('')}</tbody></table></div><p class="tiny-note">Exposed reference error (baseline → experiment): margin ${num(reference('margin')?.baseline?.mae,2)} → ${num(reference('margin')?.candidate?.mae,2)} points; total ${num(reference('total')?.baseline?.mae,2)} → ${num(reference('total')?.candidate?.mae,2)} points. Lower is better; ${num(reference('margin')?.candidate?.games,0)} games.</p><p class="tiny-note">These point estimates include overtime outcomes. Improvements were inconsistent; winner/cover probabilities and betting returns have not been validated. Use the source data and your actual offered line as research context.</p>`;
}
const modelGroupLabels={minutes:'Minutes',minutes_context:'Minutes + game context',volume_context:'Attempt volume + context',injury_context:'Archived injuries + context',shooting_context:'Shooting conversion + context'};
function minutesStudyMarkup(study) {
  if(!study?.available)return '';
  const labels={last5_mean:'Last-5 mean',last10_mean:'Last-10 mean',last5_median:'Last-5 median',last10_median:'Last-10 median',last10_winsorized:'Last-10 winsorized mean',ewma_hl3:'EWMA · 3-appearance half-life',ewma_hl5:'EWMA · 5-appearance half-life'};
  const label=study.selectedLabel||labels[study.selectedId]||study.selectedId||'Selected minutes strategy';
  return `<div class="minutes-study"><div><span class="eyebrow">MINUTES STUDY</span><strong>${esc(label)}</strong><p class="tiny-note">Selected by validation minutes MAE only · ${num(study.samples?.validation,0)} appearances</p></div><div class="minutes-study-score"><span>Validation minutes MAE ↓</span><strong>${num(study.validationBaselineMae,3)} <i>→</i> ${num(study.validationCandidateMae,3)}</strong></div></div>`;
}
function renderContextualExperiment(contextual,activeModel={}) {
  const c=contextual||{};
  const heading='<div class="panel-heading"><div><span class="eyebrow">MINUTES · MATCHUPS · AVAILABILITY</span><h2>Contextual model experiments</h2></div><span class="warning-pill">Exploratory replay</span></div>';
  if(!c.available){$('contextual-experiment').innerHTML=heading+`<p class="muted small">${esc(c.message||'No completed contextual experiment is available yet.')}</p><p class="tiny-note">Active model: ${esc(activeModel?.name||'See current model status above')}. Experimental results do not change the active forecast automatically.</p>`+minutesStudyMarkup(c.minutesStudy)+(c.warnings||[]).map(w=>`<p class="tiny-note model-warning">${esc(w)}</p>`).join('');return;}
  const samples=c.samples||{};const groups=c.groups||{};const baseline=c.baseline||{};
  const groupRows=[['baseline',{label:'Original baseline',status:'evaluated',...baseline}],...Object.entries(groups)];
  const rows=groupRows.map(([key,group])=>{const label=group.label||modelGroupLabels[key]||key.replaceAll('_',' ');if(group.status&&group.status!=='evaluated')return `<tr><td>${esc(label)}</td><td colspan="4" class="model-unavailable">${esc(group.reason||'Not evaluated')}</td></tr>`;return `<tr><td>${esc(label)}${key===c.selectedGroup?'<span class="selected-model-label">Selected challenger</span>':''}</td><td>${num(group.validation?.brier,6)}</td><td>${num(group.reference?.brier,6)}</td><td>${num(group.reference?.minutesMae,3)}</td><td>${num(group.audit?.brier,6)}</td></tr>`;}).join('');
  const coverage=c.coverage||{};const reference=coverage.reference||{};const coverageKeys=[['context','Team context'],['injuryTeam','Player-team reports'],['injuryOpponent','Opponent reports'],['injuryPlayer','Player injury status']];
  const ratio=(value,total)=>`${num(value,0)} / ${num(total,0)}`;
  const coverageMarkup=`<div class="context-coverage">${coverageKeys.map(([key,label])=>`<div><span>${esc(label)}</span><strong>${ratio(reference[key],samples.reference)}</strong></div>`).join('')}</div>`;
  const audit=c.classificationAudit||{};const excluded=Array.isArray(audit.excludedRows)?audit.excludedRows.length:audit.excludedRows;
  const cleanup=finite(audit.retainedRows)?`<p class="tiny-note">Source cleanup: <strong>${num(audit.retainedRows,0)}</strong> of ${num(audit.inputRows,0)} appearances retained; ${num(excluded,0)} excluded by source identity checks before model histories were built.</p>`:'';
  $('contextual-experiment').innerHTML=heading+`<p class="context-experiment-intro">Selected challenger: <strong>${esc(modelGroupLabels[c.selectedGroup]||c.selectedGroup||c.selectedId||'Not reported')}</strong>. Active model: <strong>${esc(activeModel?.name||'See model status above')}</strong>.</p><p class="tiny-note">Reference and audit dates have already been exposed. These comparisons are exploratory and provide no independent evidence for promotion.</p>`+minutesStudyMarkup(c.minutesStudy)+`<div class="table-scroll"><table class="model-table contextual-table"><thead><tr><th>Feature group</th><th>Validation 3PM Brier ↓</th><th>Reference 3PM Brier ↓</th><th>Reference minutes MAE ↓</th><th>Audit 3PM Brier ↓</th></tr></thead><tbody>${rows}</tbody></table></div><p class="tiny-note">Identical split counts where evaluated: ${num(samples.train,0)} training · ${num(samples.validation,0)} validation · ${num(samples.reference,0)} exposed reference · ${num(samples.audit,0)} exposed audit.</p><div class="context-subtitle">REFERENCE SOURCE COVERAGE · APPEARANCES</div>${coverageMarkup}<details class="coverage-details"><summary>Coverage across all splits</summary><div class="table-scroll"><table class="model-table"><thead><tr><th>Split</th>${coverageKeys.map(([,label])=>`<th>${esc(label)}</th>`).join('')}</tr></thead><tbody>${['train','validation','reference','audit'].map(split=>`<tr><td>${esc(split)}</td>${coverageKeys.map(([key])=>`<td>${ratio(coverage[split]?.[key],samples[split])}</td>`).join('')}</tr>`).join('')}</tbody></table></div></details>${cleanup}<p class="context-experiment-decision">${esc(c.decision||'No deployment change is authorized by these exploratory results.')}</p>${(c.warnings||[]).map(w=>`<p class="tiny-note model-warning">${esc(w)}</p>`).join('')}<p class="tiny-note">${c.updatedAt?'Experiment updated '+esc(timestamp(c.updatedAt)):'Experiment timestamp unavailable'}. Missing injury information is not proof of availability; these metrics are not historical sportsbook returns.</p>`;
  $('contextual-experiment').insertAdjacentHTML('beforeend',gameStudyMarkup(c.gameStudy));
  $('contextual-experiment').insertAdjacentHTML('beforeend',broadStudyMarkup(c.broadStudy));
}
function renderContextualProjection() {
  const c=state.data?.contextualModel;
  $('contextual-projection').classList.toggle('hidden',!c);
  if(!c)return;
  addSources(c.injurySources||[]);
  if(!c.available||!c.prediction){$('contextual-projection-content').innerHTML=`<p class="muted small">${esc(c.message||'A contextual challenger is unavailable for this player and date.')}</p>${(c.warnings||[]).map(w=>`<p class="tiny-note model-warning">${esc(w)}</p>`).join('')}`;return;}
  const p=c.prediction,prob=c.probabilities||{},coverage=c.coverage||{};
  const known=value=>value===true?'Available':value===false?'Unavailable':'Unknown';
  const playerStatus=typeof c.playerStatus==='string'?c.playerStatus:c.playerStatus?.status;
  const side=state.analyzed?.side||'over';
  const sideLabel=side==='under'?'Under':'Over';
  const sideProb=side==='under'?prob.underProbability:prob.overProbability;
  $('contextual-projection-content').innerHTML=`<p class="contextual-model-name">${esc(p.label||p.modelId||'Contextual challenger')}</p><div class="projection-grid"><div class="projection-metric"><div class="stat-label">Expected minutes</div><div class="stat-value">${num(p.expectedMinutes)}</div></div><div class="projection-metric"><div class="stat-label">Expected threes</div><div class="stat-value">${num(p.expectedThrees,2)}</div></div><div class="projection-metric"><div class="stat-label">${sideLabel} ${num(state.analyzed?.line)} probability</div><div class="stat-value">${pct(sideProb,1)}</div></div></div><div class="challenger-coverage">${[['context','Team context'],['injuryTeam','Team injury report'],['injuryOpponent','Opponent report'],['injuryPlayer','Player status']].map(([key,label])=>`<span>${label}<strong>${known(coverage[key])}</strong></span>`).join('')}</div>${playerStatus?`<p class="tiny-note">Archived player status: ${esc(playerStatus)}</p>`:''}<p class="method-note">${esc(/^minutes_a/.test(p.modelId||'')?'This candidate changes recent-minute weighting and the count distribution. Injuries and opponent data are shown as research context, not fitted adjustments in this selected candidate.':p.method||'Experimental model using available pregame context.')} This comparison does not replace the active model and is not a validated betting edge.</p>${(c.warnings||[]).map(w=>`<p class="tiny-note model-warning">${esc(w)}</p>`).join('')}`;
  $('contextual-projection-content').insertAdjacentHTML('beforeend',contextualInputsMarkup(c));
  addSources(c.injurySources||[]);
}
function gameStudyMarkup(study) {
  if(!study?.available)return '';
  return `<div class="context-subtitle">GAME MARGIN & TOTAL EXPERIMENTS</div><p class="tiny-note">Separate point-estimate tests. Each target was selected on validation MAE; exposed historical comparisons did not demonstrate a consistent improvement.</p><div class="table-scroll"><table class="model-table"><thead><tr><th>Target</th><th>Validation MAE</th><th>Reference MAE</th><th>Audit MAE</th></tr></thead><tbody>${['margin','total'].map(key=>`<tr><td>${key==='margin'?'Home scoring margin':'Full-game total'}</td>${['validation','reference','audit'].map(split=>`<td>${num(study.targets?.[key]?.[split]?.baseline?.mae,2)} → ${num(study.targets?.[key]?.[split]?.candidate?.mae,2)}</td>`).join('')}</tr>`).join('')}</tbody></table></div><p class="tiny-note">Baseline → experiment; lower is better. ${num(study.samples?.train,0)} training, ${num(study.samples?.validation,0)} validation, ${num(study.samples?.reference,0)} reference, ${num(study.samples?.audit,0)} audit games. No calibrated cover/winner probabilities or sportsbook ROI.</p><p class="tiny-note">Future paired game forecasts: ${num(study.paper?.forecasts,0)} recorded; ${num(study.paper?.gradedGames,0)} graded.</p>`;
}
function broadStudyMarkup(study) {
  if(!study?.available)return '';
  const names={all:'All eligible appearances',rotation:'Prior average ≥20 minutes',threePointRotation:'Prior ≥20 minutes & ≥3 attempts',outsideOriginalCohort:'Outside original 90-player cohort'};
  return `<div class="context-subtitle">BROADER PLAYER COVERAGE · FROZEN MODEL</div><p class="tiny-note">${num(study.sourceCounts?.rows,0)} historical appearances across ${num(study.sourceCounts?.players,0)} players. Same frozen original and challenger; no refitting or reselection.</p><div class="table-scroll"><table class="model-table"><thead><tr><th>Prior-defined group</th><th>Reference sample</th><th>Reference Brier</th><th>Audit Brier</th></tr></thead><tbody>${Object.entries(names).map(([key,label])=>{const s=study.strata?.[key]||{};return `<tr><td>${label}</td><td>${num(s.reference?.candidate?.appearances,0)}</td><td>${num(s.reference?.baseline?.brier,6)} → ${num(s.reference?.candidate?.brier,6)}</td><td>${num(s.audit?.baseline?.brier,6)} → ${num(s.audit?.candidate?.brier,6)}</td></tr>`;}).join('')}</tbody></table></div><p class="tiny-note">Baseline → challenger; lower is better. Groups overlap and use only prior appearances. Low-volume players make aggregate Brier easier; inspect the three-point rotation group. Historical diagnostics are not independent future evidence or sportsbook returns.</p>`;
}
function contextualInputsMarkup(c) {
  const f=c.contextFeatures||{},i=c.injuryInputs||{};
  const items=[['Team rest',finite(f.teamRestDays)?num(f.teamRestDays,0)+' days':'Unknown'],
    ['Opponent rest',finite(f.opponentRestDays)?num(f.opponentRestDays,0)+' days':'Unknown'],
    ['Team games in 4 days',num(f.teamGamesIn4Days,0)],['Opponent pace / 48',num(f.opponentLast10Pace48,1)],
    ['Opponent 3PA allowed / 100',num(f.opponentLast10ThreeAttemptsAllowedPer100,1)],
    ['Opponent 3P% allowed',pct(f.opponentLast10ThreePctAllowed,1)],
    ['Prior 5 start rate',pct(f.playerLast5StartRate,0)],['Prior competitive minutes',num(f.playerLast5CompetitiveMinutes,1)],
    ['Teammates listed Out',num(i['role.injury_teammates_out'],0)],
    ['Opponents listed Out',num(i.opponentOutCount,0)],
    ['Measured teammate minutes absent',num(i['role.injury_teammate_prior_minutes_out'],1)],
    ['Measured teammate 3PA absent',num(i['role.injury_teammate_prior_3pa_out'],1)]];
  return `<details class="coverage-details"><summary>Pregame research inputs</summary><div class="context-coverage">${items.map(([name,value])=>`<div><span>${esc(name)}</span><strong>${esc(value)}</strong></div>`).join('')}</div><p class="tiny-note">Opponent rates use up to 10 prior regular-season games. Pace is a box-score estimate; prior starts are not a confirmed lineup. Competitive minutes use prior games with final margins below 20. Absence weights are measured prior roles, not minutes automatically reassigned to this player. Missing or unmatched roles remain unknown.</p>${c.injuryAsOf?`<p class="tiny-note">Latest selected official report: ${esc(timestamp(c.injuryAsOf))}.</p>`:''}</details>`;
}
function describeCoverage(value) {
  if(typeof value==='string')return value;
  if(Array.isArray(value))return value.filter(v=>typeof v==='string').join(' · ');
  if(value&&typeof value==='object')return Object.entries(value).filter(([,v])=>typeof v==='string'||typeof v==='number').map(([k,v])=>k.replace(/([a-z])([A-Z])/g,'$1 $2')+': '+v).join(' · ');
  return '';
}
function renderModelStatus(data) {
  renderContextualExperiment(data.contextual,data.activeModel);
  const active=data.activeModel||{};
  if(!data.available) {
    $('model-content').innerHTML=`<div class="model-empty"><div><strong>No completed historical report yet.</strong><p class="tiny-note">The current player estimate remains experimental. Historical validation and test results will appear here when a run finishes.</p></div><span class="subtle-pill">${esc(active.name||'Model status unavailable')}</span></div>`;
    return;
  }
  const s=data.summary||{};const validation=s.validation||{};const test=s.test||s;
  const testExposure=s.holdoutReused===false?'First-pass test report':s.holdoutReused===true?'Previously exposed test period':'Test exposure status not reported';
  const cohort=describeCoverage(s.cohort);const coverage=describeCoverage(s.coverage);
  let range='';if(typeof s.testDateRange==='string')range=s.testDateRange;else if(Array.isArray(s.testDateRange))range=s.testDateRange.join(' to ');else if(s.testDateRange&&typeof s.testDateRange==='object')range=[s.testDateRange.start||s.testDateRange.from,s.testDateRange.end||s.testDateRange.to].filter(Boolean).join(' to ');
  const change=finite(s.relativeBrierImprovement)?`${s.relativeBrierImprovement>0?'+':''}${pct(s.relativeBrierImprovement,2)}`:'—';
  let reportLink='';try{const url=new URL(s.reportUrl||'/api/model-report',window.location.origin);if(url.origin===window.location.origin)reportLink=url.href;}catch{}
  const names={baseline:s.baselineName||'Original baseline',candidate:s.candidateName||'Selected candidate'};
  const rows=[['baseline',names.baseline],['candidate',names.candidate]].map(([key,label])=>`<tr><td>${esc(label)}</td><td>${num(validation[key+'Brier'],6)}</td><td>${num(validation[key+'Mae'],3)}</td><td>${num(test[key+'Brier'],6)}</td><td>${num(test[key+'Mae'],3)}</td></tr>`).join('');
  const paper=data.paper;
  const paperMarkup=paper?`<div class="model-paper"><div><span class="eyebrow">PROSPECTIVE PAPER TRACKING</span><p><strong>${num(paper.forecasts,0)}</strong> saved forecasts <span>·</span> <strong>${num(paper.gradedAppearances,0)}</strong> graded appearances <span>·</span> <strong>${num(paper.ungraded,0)}</strong> awaiting outcomes</p></div><div class="model-paper-metrics"><span>Brier <strong>${num(paper.brier,6)}</strong></span><span>MAE <strong>${num(paper.mae,3)}</strong></span></div><p class="tiny-note">${esc(paper.scope||'Forecasts saved before tipoff and evaluated as eligible outcomes become available. No betting-profit claims.')}</p>${paper.warnings?.length?`<details><summary>${paper.warnings.length} forecast coverage note${paper.warnings.length===1?'':'s'}</summary>${paper.warnings.map(w=>`<p class="tiny-note model-warning">${esc(w)}</p>`).join('')}</details>`:''}</div>`:'';
  $('model-content').innerHTML=`<div class="model-overview"><div class="model-active"><span class="eyebrow">ACTIVE IN RESEARCH</span><strong>${esc(active.name||active.id||'Not reported')}</strong><small>${esc(active.status||'Promotion status not reported')}</small></div><div class="model-population"><span><strong>${num(s.players,0)}</strong> players</span><span><strong>${num(s.appearances,0)}</strong> observed appearances</span><span><strong>${num(s.validationAppearances,0)}</strong> validation</span><span><strong>${num(s.testAppearances,0)}</strong> test</span></div></div><div class="model-test-label"><span class="${s.holdoutReused===true?'warning-pill':'subtle-pill'}">${esc(testExposure)}</span><span>${esc(range)}</span></div><div class="table-scroll"><table class="model-table"><thead><tr><th>Model</th><th>Validation Brier ↓</th><th>Validation MAE ↓</th><th>Test Brier ↓</th><th>Test MAE ↓</th></tr></thead><tbody>${rows}</tbody></table></div><div class="model-decision"><p>${esc(s.decision||'No promotion decision was reported.')}</p><span>Test Brier improvement <strong>${esc(change)}</strong></span></div>${paperMarkup}${cohort?`<p class="tiny-note"><strong>Cohort:</strong> ${esc(cohort)}</p>`:''}${coverage?`<p class="tiny-note"><strong>Coverage:</strong> ${esc(coverage)}</p>`:''}<p class="tiny-note">Counts are unique player-game appearances. Diagnostic half-lines are averaged within each appearance; they are not independent bets or actual historical sportsbook lines. Lower Brier means better probability accuracy; lower MAE means smaller error in threes made. These checks do not measure ROI or establish a profitable edge.</p>${(data.warnings||[]).map(w=>`<p class="tiny-note model-warning">${esc(w)}</p>`).join('')}<div class="model-report-footer"><span>${data.updatedAt?'Report generated '+esc(timestamp(data.updatedAt)):'Report generation time unavailable'}</span>${reportLink?`<a href="${esc(reportLink)}" target="_blank" rel="noopener noreferrer">View full model report ↗</a>`:''}</div>`;
}
async function loadModelStatus() {
  const req=begin('model');$('refresh-model').disabled=true;$('refresh-model').textContent='Loading results…';
  try {const data=await api('/api/model-status',{signal:req.signal});if(!current('model',req.version))return;state.modelStatus=data;renderModelStatus(data);}
  catch(error){if(error.name==='AbortError')return;$('model-content').innerHTML=`<p class="muted small">Historical report unavailable: ${esc(error.message)}</p><p class="tiny-note">Player research remains available. Refresh results after the historical run completes.</p>`;renderContextualExperiment({available:false,message:'Contextual experiment status could not be retrieved.'});}
  finally{if(current('model',req.version)){$('refresh-model').disabled=false;$('refresh-model').textContent='↻ Refresh results';}}
}
async function loadStatus() {try{const data=await api('/api/status');$('provider-status').innerHTML=(data.providers||[]).map(p=>`<div class="source-provider"><span class="status-dot ${/ready|available|connected|configured|active/i.test(p.status||'')&&!/not|unconfigured|unavailable/i.test(p.status||'')?'ready':''}"></span><div>${esc(p.name)}<small>${esc(p.detail||p.status||'Status unknown')}</small></div></div>`).join('');}catch{$('provider-status').innerHTML='<p class="muted small">Provider status unavailable.</p>';}}
function consensusMarkup(rows=[]) {
  if(!rows.length)return '';
  return `<div class="consensus-box"><div class="odds-market-title">Hard Rock vs market <span>${rows.length} lines</span></div><div class="table-scroll"><table class="consensus-table"><thead><tr><th>Market</th><th>Selection</th><th>HR</th><th>Fair %</th><th>EV %</th><th>Books</th></tr></thead><tbody>${rows.map(r=>`<tr class="${r.flag?'consensus-flag':''}"><td>${esc(r.market)}</td><td>${esc(r.selection)}${r.warning?' *':''}</td><td>${esc(price(r.targetPrice))}</td><td>${pct(r.fairProbability,1)}</td><td>${finite(r.ev)?(r.ev>0?'+':'')+(r.ev*100).toFixed(1)+'%':'—'}</td><td>${num(r.bookCount,0)}</td></tr>`).join('')}</tbody></table></div>${rows.some(r=>r.warning)?'<p class="tiny-note">* Integer line: two-way EV ignores push probability.</p>':''}</div>`;
}
async function loadOdds() {
  if(!state.game)return;const req=begin('odds');$('load-odds').disabled=true;$('load-odds').textContent='Loading prices…';$('odds-content').innerHTML='<p class="tiny-note">Requesting the selected game’s markets…</p>';
  try{const data=await api('/api/odds?'+new URLSearchParams({game:state.game.id,date:$('game-date').value}),{signal:req.signal});if(!current('odds',req.version))return;addSources(data.sources);const selectedName=(state.players.find(p=>String(p.id)===$('player').value)?.name||'').toLowerCase();const markets=(data.markets||[]).map(m=>m.market==='player_threes'?{...m,outcomes:(m.outcomes||[]).filter(o=>selectedName&&(o.player||o.description||'').toLowerCase()===selectedName)}:m).filter(m=>m.market!=='player_threes'||m.outcomes.length);$('odds-content').innerHTML=(data.message?`<p class="tiny-note">${esc(data.message)}</p>`:'')+(data.configured?'<p class="tiny-note">Game lines are shown for both sides. Threes props are filtered to the selected player.</p>':'')+(!data.configured?'<p class="tiny-note">Set ODDS_API_KEY in the server’s local .env file to enable the feed. Manual line entry above already works.</p>':'')+(data.warnings||[]).map(w=>`<p class="tiny-note odds-warning">${esc(w)}</p>`).join('')+consensusMarkup(data.consensus||[])+markets.map(m=>{const label={h2h:'Moneyline',spreads:'Spread',totals:'Total',player_threes:'Player threes'}[m.market]||m.market;return `<div class="odds-market"><div class="odds-market-title">${esc(m.bookmaker)} <span>${esc(label)}</span></div>${m.pricingType==='prediction_market'?'<div class="exchange-label">Prediction market · verify contract & fees</div>':''}${(m.outcomes||[]).map(o=>`<div class="odds-outcome"><span>${esc(o.player?o.player+' · ':'')}${esc(o.name)}${finite(o.point)?' '+esc(o.point):''}</span><strong>${esc(price(o.price))}</strong></div>`).join('')}<p class="tiny-note">Source updated ${esc(timestamp(m.updatedAt))}</p></div>`;}).join('')+(data.configured&&!markets.length?'<p class="tiny-note">No matching markets returned. Availability varies by book and game; missing prices are not inferred.</p>':'');}
  catch(error){if(error.name==='AbortError')return;$('odds-content').innerHTML=`<p class="tiny-note odds-warning">${esc(error.message)}</p>`;}
  finally{if(current('odds',req.version)){$('load-odds').disabled=false;$('load-odds').textContent='Refresh sportsbook lines ↗';}}
}
async function loadPrediction() {
  if(!state.game)return;const req=begin('prediction');$('load-prediction').disabled=true;$('load-prediction').textContent='Loading contracts…';
  try{const data=await api('/api/prediction?'+new URLSearchParams({game:state.game.id,date:$('game-date').value}),{signal:req.signal});if(!current('prediction',req.version))return;addSources(data.sources);const contracts=data.contracts||[];const cents=value=>finite(value)?num(Number(value)*100,1)+'¢':'—';
    $('prediction-content').innerHTML='<p class="tiny-note">Prediction contracts · reference quotes. Fees, market depth, and settlement differences are not included.</p>'+(data.message?`<p class="tiny-note">${esc(data.message)}</p>`:'')+(data.warnings||[]).map(w=>`<p class="tiny-note odds-warning">${esc(w)}</p>`).join('')+contracts.slice(0,20).map(c=>{const url=safeUrl(c.url);return `<div class="odds-market"><div class="odds-market-title">${url?`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(c.title)} ↗</a>`:esc(c.title)}</div>${c.subtitle?`<p class="tiny-note">${esc(c.subtitle)}</p>`:''}<div class="odds-outcome"><span>YES ask${finite(c.yesAskSize)?' · '+num(c.yesAskSize,0)+' contracts':''}</span><strong>${cents(c.yesAsk)}</strong></div><div class="odds-outcome"><span>NO ask${finite(c.noAskSize)?' · '+num(c.noAskSize,0)+' contracts':''}</span><strong>${cents(c.noAsk)}</strong></div><p class="tiny-note">Volume ${num(c.volume,0)} · Open interest ${num(c.openInterest,0)}<br>${c.updatedAt?'Source updated '+esc(timestamp(c.updatedAt)):'Source quote time unavailable'}${c.observedAt?'<br>Observed '+esc(timestamp(c.observedAt)):''}${c.stale?'<br>Stale cached observation':''}</p>${c.rules?`<details class="manual-odds"><summary>Settlement rules</summary><p class="tiny-note">${esc(c.rules)}</p></details>`:''}</div>`;}).join('')+(!contracts.length?'<p class="tiny-note">No matching Kalshi contracts were returned for this game.</p>':'');
  }catch(error){if(error.name==='AbortError')return;$('prediction-content').innerHTML=`<p class="tiny-note odds-warning">${esc(error.message)}</p>`;}
  finally{if(current('prediction',req.version)){$('load-prediction').disabled=false;$('load-prediction').textContent='Refresh Kalshi game contracts ↗';}}
}
function pickUnits(value) { return finite(value)?`${Number(value)>0?'+':''}${num(value,2)} u`:'—'; }
function pickEvidenceMarkup(bet) {
  const grading=bet.grading||{},source=grading.source||{},url=safeUrl(source.url),parts=[];
  if(finite(grading.actualValue)) {
    const label={player_threes:'Three-pointers made',player_3pm:'Three-pointers made',game_total:'Game total',total:'Game total',totals:'Game total',spread:'Selected-team margin',spreads:'Selected-team margin'}[bet.market]||'Recorded result';
    parts.push(`<span>${esc(label)} <strong>${esc(num(grading.actualValue,Number.isInteger(Number(grading.actualValue))?0:1))}</strong></span>`);
  }
  if(finite(grading.awayScore)&&finite(grading.homeScore))parts.push(`<span>Score: ${esc(grading.awayTeamName||'Away')} ${esc(num(grading.awayScore,0))} · ${esc(grading.homeTeamName||'Home')} ${esc(num(grading.homeScore,0))}</span>`);
  if(finite(grading.playerMinutes))parts.push(`<span>Player minutes ${esc(num(grading.playerMinutes,1))}</span>`);
  const times=[`Last checked: ${bet.checkedAt||grading.checkedAt?timestamp(bet.checkedAt||grading.checkedAt):'Not yet checked'}`,`Source retrieved: ${source.fetchedAt?timestamp(source.fetchedAt):'Unavailable'}`,`Source updated: ${source.updatedAt||source.publishedAt?timestamp(source.updatedAt||source.publishedAt):'Unavailable'}`];
  return `${parts.length?`<div class="pick-actual">${parts.join('')}</div>`:''}${grading.reason?`<p class="pick-reason">${esc(grading.reason)}</p>`:''}${source.stale?'<p class="pick-warning">Stale source — a fresh result has not been verified.</p>':''}${bet.correctionReview?`<p class="pick-warning">Result correction needs review${typeof bet.correctionReview==='string'?': '+esc(bet.correctionReview):bet.correctionReview.message?': '+esc(bet.correctionReview.message):'.'}</p>`:''}<details class="pick-evidence"><summary>Result evidence & timestamps</summary><div>${times.map(t=>`<span>${esc(t)}</span>`).join('')}${url?`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(source.source||source.name||'Game statistics source')} ↗</a>`:'<span>Source link unavailable</span>'}${grading.identityVerified===false?'<span class="pick-warning">Game or player identity is not verified.</span>':''}${grading.includesOvertime===true?'<span>Includes overtime.</span>':''}</div></details>`;
}
function clvMarkup(bet) {
  const c=bet.clv;
  if(!c){
    return `<form class="close-form" data-bet-id="${esc(bet.id)}"><span class="tiny-note">Record closing price</span><div class="close-form-row"><input name="closingLine" type="number" step="0.5" value="${esc(bet.line)}" aria-label="Closing line" required><input name="closingOdds" type="number" step="1" placeholder="Close odds" aria-label="Closing odds" required><input name="closingOppositeOdds" type="number" step="1" placeholder="Opp odds (opt)" aria-label="Opposite closing odds"><button type="submit" class="button secondary">Save close</button></div></form>`;
  }
  const basis=c.clvBasis==='no_vig'?'no-vig':c.clvBasis==='with_vig'?'with-vig':'line moved';
  const metric=finite(c.clvProb)?`${c.clvProb>0?'+':''}${(c.clvProb*100).toFixed(1)} pp`:finite(c.lineMove)?`${c.lineMove>0?'+':''}${num(c.lineMove,1)} line`:'—';
  const tone=finite(c.clvProb)?(c.clvProb>0?'win':'loss'):(finite(c.lineMove)?(c.lineMove>0?'win':'loss'):'');
  return `<div class="clv-badge"><span>Close ${esc(c.closingLine)} @ ${esc(price(c.closingOdds))} (${esc(basis)})</span><strong class="${tone}">CLV ${esc(metric)}</strong></div>`;
}
function renderBets() {
  const data=state.bets,summary=data?.summary||{},counts=summary.counts||{},bets=data?.bets||[];
  $('bet-count').textContent=finite(summary.total)?num(summary.total,0):bets.length;
  $('bets-summary').innerHTML=[['Wins',counts.win,'win'],['Losses',counts.loss,'loss'],['Pushes',counts.push,'push'],['Pending',counts.pending,'pending'],['Net units',summary.unitProfit,'units']].map(([label,value,kind])=>`<div class="pick-summary-metric ${kind}"><span>${label}</span><strong>${kind==='units'?esc(pickUnits(value)):esc(num(value,0))}</strong>${kind==='units'?'<small>Graded picks only</small>':''}</div>`).join('');
  const clvNote=finite(summary.clvCount)&&Number(summary.clvCount)>0?`CLV (${num(summary.clvCount,0)} closed): avg ${summary.avgClvProb>0?'+':''}${(Number(summary.avgClvProb)*100).toFixed(2)} pp · ${pct(summary.positiveClvRate,0)} positive`:null;
  const extra=[finite(counts.void)&&Number(counts.void)>0?`${num(counts.void,0)} void`:null,finite(counts.needs_review)&&Number(counts.needs_review)>0?`${num(counts.needs_review,0)} need review`:null,finite(summary.pendingUnits)?`${num(summary.pendingUnits,0)} units pending`:null,clvNote].filter(Boolean);
  const statusLabels={win:'Win',loss:'Loss',push:'Push',void:'Void',pending:'Pending',needs_review:'Needs review'};
  $('bets-content').innerHTML=(extra.length?`<p class="pick-count-note">${extra.map(esc).join(' · ')}</p>`:'')+(bets.length?`<div class="pick-list">${bets.map(bet=>{const result=statusLabels[bet.status]?bet.status:'unknown',checked=bet.checkedAt||bet.grading?.checkedAt;return `<article class="pick-card"><div class="pick-card-heading"><div><h3>${esc(bet.label||'Recorded pick')}</h3><p>${esc(formatDate(bet.gameStart||bet.date,{month:'short',day:'numeric',year:'numeric',...(bet.gameStart?{hour:'numeric',minute:'2-digit'}:{})}))}${bet.gameStart?' ET':''}</p></div><span class="pick-result ${result}">${statusLabels[result]||'Unknown'}</span></div><div class="pick-values"><div><span>Recorded odds</span><strong>${esc(price(bet.odds))}</strong></div><div><span>Unit size</span><strong>${finite(bet.units)?esc(num(bet.units,0))+' u':'—'}</strong></div><div><span>Net units</span><strong class="${result}">${esc(pickUnits(bet.unitProfit))}</strong></div></div>${clvMarkup(bet)}${pickEvidenceMarkup(bet)}<p class="pick-last-check">${checked?'Last checked '+esc(timestamp(checked)):'Awaiting first result check'}</p></article>`;}).join('')}</div>`:'<p class="muted small pick-empty">No picks have been recorded.</p>')+(data.warnings||[]).map(w=>`<p class="pick-warning">${esc(typeof w==='string'?w:w.message||'A result needs review.')}</p>`).join('');
  $('bets-content').querySelectorAll('.close-form').forEach(form=>form.addEventListener('submit',async e=>{
    e.preventDefault();
    const fd=new FormData(form);
    const payload={id:form.dataset.betId,closingLine:Number(fd.get('closingLine')),closingOdds:Number(fd.get('closingOdds'))};
    const opp=String(fd.get('closingOppositeOdds')||'').trim();
    if(opp)payload.closingOppositeOdds=Number(opp);
    try{await api('/api/bets/close',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});await loadBets({quiet:true});toast('Closing price saved.');}
    catch(err){toast('Could not save close: '+err.message);}
  }));
}
async function loadBets({refresh=false,quiet=false}={}) {
  if(state.betsRefreshing)return;
  const req=begin('bets');state.betsRefreshing=refresh;
  $('refresh-bets').disabled=true;
  if(refresh)$('refresh-bets').textContent='Checking results…';
  if(!quiet)$('bets-status').textContent=refresh?'Checking published results for your recorded picks…':'Loading your recorded picks…';
  $('bets-status').classList.remove('error');
  try {
    const data=await api(refresh?'/api/bets/refresh':'/api/bets',{signal:req.signal,...(refresh?{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}:{})});
    if(!current('bets',req.version))return;
    if(!Array.isArray(data.bets))throw new Error('The pick tracker returned an invalid response.');
    state.bets=data;renderBets();
    $('bets-status').textContent=refresh?'Result check completed. Individual source times appear with each pick.':'Recorded results loaded. Use Check results to fetch the latest game statistics.';
  } catch(error) {
    if(error.name==='AbortError')return;
    $('bets-status').textContent=`${refresh?'Could not check results':'Could not load your picks'}: ${error.message}${state.bets?' Showing the last loaded snapshot.':''}`;
    $('bets-status').classList.add('error');
  } finally {
    if(current('bets',req.version)){state.betsRefreshing=false;$('refresh-bets').disabled=false;$('refresh-bets').textContent='↻ Check results';}
  }
}
async function loadWatchlist(){try{const data=await api('/api/watchlist');state.watchlist=data.items||[];renderWatchlist();}catch{$('watch-items').innerHTML='<p class="muted small">Watchlist unavailable. Check that the local server is running.</p>';}}
function renderWatchlist(){$('watch-count').textContent=state.watchlist.length;$('watch-items').innerHTML=state.watchlist.length?state.watchlist.map(item=>`<div class="watch-item"><button class="watch-open" data-watch="${esc(item.id)}">${esc(item.playerName||'Saved player')}<span>${item.side==='under'?'U':'O'} ${esc(item.line)} 3PM · ${esc(price(item.odds))}<br>${esc(formatDate(item.date))}</span></button><button class="watch-remove" data-remove="${esc(item.id)}" aria-label="Remove ${esc(item.playerName||'prop')} from watchlist">×</button></div>`).join(''):'<p class="muted small">Save a prop to return to your research.</p>';$('watch-items').querySelectorAll('[data-watch]').forEach(b=>b.addEventListener('click',()=>openWatch(state.watchlist.find(i=>String(i.id)===b.dataset.watch))));$('watch-items').querySelectorAll('[data-remove]').forEach(b=>b.addEventListener('click',async()=>{try{await api('/api/watchlist?'+new URLSearchParams({id:b.dataset.remove}),{method:'DELETE'});await loadWatchlist();}catch(e){toast(e.message);}}));}
async function saveProp(){if(!state.analyzed)return;try{await api('/api/watchlist',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(state.analyzed)});await loadWatchlist();toast('Prop saved to your watchlist.');}catch(e){toast('Could not save: '+e.message);}}
async function trackPick(){
  if(!state.analyzed||!state.game)return;
  const s=state.analyzed;
  const side=s.side||'over';
  const playerName=state.data?.player?.name||s.playerName||'Player';
  const label=`${playerName} ${side} ${s.line} threes`;
  const payload={
    gameId:s.gameId,date:s.date,gameStart:state.game.date,
    homeTeamId:String(state.game.home.id),awayTeamId:String(state.game.away.id),
    market:'player_threes',side,line:s.line,odds:s.odds,
    teamId:s.teamId,playerId:s.playerId,label,
    idempotencyKey:`player_threes:${s.gameId}:${s.playerId}:${side}:${s.line}:${s.odds}`
  };
  try{await api('/api/bets',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});await loadBets({quiet:true});toast('Pick recorded (1u).');}
  catch(e){toast('Could not track pick: '+e.message);}
}
async function openWatch(item){if(!item)return;$('game-date').value=item.date;$('side').value=item.side||'over';$('line').value=item.line;$('odds').value=item.odds;$('opposite-odds').value='';$('minutes').value=item.minutes??'';clearSelection();state.games=[];await loadGames({preserve:false});const game=state.games.find(g=>String(g.id)===String(item.gameId));if(!game){toast('This saved game is not available from the schedule feed.');return;}await selectGame(game,{teamId:item.teamId,playerId:item.playerId});if($('player').value!==String(item.playerId)){setStatus('The saved player is no longer on the returned roster. Choose a player to continue.',true);return;}await research();$('research').scrollIntoView({behavior:'smooth',block:'start'});}
function manualBreakEven(){const odds=Number($('manual-price').value);$('manual-break-even').textContent=!Number.isFinite(odds)||Math.abs(odds)<100?'Enter +100 or higher, or −100 or lower.':`Break-even: ${pct(odds>0?100/(odds+100):Math.abs(odds)/(Math.abs(odds)+100),2)} · decimal price ${num(odds>0?1+odds/100:1+100/Math.abs(odds),3)}`;}

$('game-date').value=todayET();
$('game-date').addEventListener('change',()=>{if(!$('game-date').value)return;clearSelection();state.games=[];state.sources=[];loadGames({preserve:false});});
$('refresh').addEventListener('click',async()=>{loadBets();await loadGames();if(state.analyzed)await research({quiet:true});if(state.game)loadMatchup();loadStatus();loadModelStatus();});
$('team').addEventListener('change',()=>loadRoster());
$('player-search').addEventListener('input',()=>{resetResearch();renderPlayerOptions();});
$('player').addEventListener('change',resetResearch);
['side','line','odds','opposite-odds','minutes'].forEach(id=>$(id).addEventListener('input',()=>{cancel('research');$('analyze').disabled=!$('player').value||!state.game;$('analyze').innerHTML='Analyze prop <span aria-hidden="true">↗</span>';if(state.data)setStatus('Inputs changed. Select Analyze prop to update the results; displayed research uses the line shown by the player name.');}));
$('research-form').addEventListener('submit',e=>{e.preventDefault();research();});
$('save-prop').addEventListener('click',saveProp);
$('track-pick').addEventListener('click',trackPick);
$('toggle-log').addEventListener('click',()=>{state.showAll=!state.showAll;renderLog();});
$('load-odds').addEventListener('click',loadOdds);
$('load-prediction').addEventListener('click',loadPrediction);
$('refresh-model').addEventListener('click',loadModelStatus);
$('refresh-bets').addEventListener('click',()=>loadBets({refresh:true}));
$('manual-price').addEventListener('input',manualBreakEven);
document.querySelector('a[href="#watchlist"]').addEventListener('click',()=>document.querySelector('.sidebar').classList.toggle('show-watchlist'));
setInterval(()=>{if(!document.hidden){loadGames();loadBets({quiet:true});}},60000);
setInterval(()=>{if(!document.hidden&&state.game)loadMatchup();},300000);
setInterval(()=>{if(!document.hidden&&state.analyzed&&JSON.stringify(inputs())===JSON.stringify(state.analyzed))research({quiet:true});},120000);
manualBreakEven();Promise.allSettled([loadGames(),loadStatus(),loadWatchlist(),loadModelStatus(),loadBets()]);
