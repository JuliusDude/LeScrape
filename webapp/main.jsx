import React,{useEffect,useState} from "react";
import {createRoot} from "react-dom/client";
import "./style.css";
import Results from "./Results";
import SaveRun from "./SaveRun";
import CourtSelect from "./CourtSelect";
import FolderPicker from "./FolderPicker";
import {captureDownloads,captureLabel,captureSections} from "./captureModes";

const allSections=Object.keys(captureSections);
const defaults={state:"",district:"",complex:"",establishment:"",type:"",complexValue:"",flag:"Y",year:"",status:"",limit:"100",capture_sections:allSections,output_directory:""};
const clock=s=>[Math.floor(s/3600),Math.floor(s/60)%60,s%60].map(n=>String(n).padStart(2,"0")).join(":");

function describeIssue(event){
  if(event.stage==="Portal connection" && event.message.includes("RemoteDisconnected")){
    const attempt=event.message.match(/\(attempt (\d+)\)/)?.[1];
    return "The portal closed the connection before sending a response. V2 will retry this request."+
      (attempt?" Attempt "+attempt+" for this request.":"");
  }
  return event.message;
}

function currentView(){
  return ({"#results":"results","#sheet":"sheet"})[location.hash] || "capture";
}

function App(){
  const [view,setView]=useState(currentView);
  useEffect(()=>{const change=()=>setView(currentView());window.addEventListener("hashchange",change);return ()=>window.removeEventListener("hashchange",change);},[]);
  const [form,setForm]=useState(defaults),[job,setJob]=useState({state:"Connecting"}),[answer,setAnswer]=useState(""),[error,setError]=useState(""),[offline,setOffline]=useState(false),[sending,setSending]=useState(false);
  const [pickingFolder,setPickingFolder]=useState(false);
  useEffect(()=>{let mounted=true,timer; async function poll(){try{const r=await fetch("/api/status",{cache:"no-store"});if(!r.ok)throw Error();const next=await r.json();if(mounted){setJob(next);setOffline(false);}}catch{if(mounted)setOffline(true);}finally{if(mounted)timer=setTimeout(poll,1000);}}poll();return()=>{mounted=false;clearTimeout(timer);};},[]);
  useEffect(()=>setAnswer(""),[job.challenge]);
  const [limit,setLimit]=useState("");
  const [startingCase,setStartingCase]=useState("");
  const [limitError,setLimitError]=useState("");
  useEffect(()=>{
    if(job.state==="Choose limit"){
      setLimit(String(Math.min(100,job.available)));
      setStartingCase("");
      setLimitError("");
    }
  },[job.selection]);
  const idle=["Ready","Complete","Partial","Failed","Cancelled"].includes(job.state);
  const formDisabled=!idle||sending||offline||pickingFolder;
  async function requestJson(path,payload,fallback){
    const response=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw Error(data.error||fallback);
    return data;
  }
  async function post(path,payload){
    const setRequestError=["/api/limit","/api/cancel-search"].includes(path)?setLimitError:setError;
    setSending(true);
    setRequestError("");
    try {
      await requestJson(path,payload,"Request was rejected. Check the current run status.");
      if(path==="/api/limit")setForm(previous=>({...previous,output_directory:""}));
      const updated=await fetch("/api/status");
      setJob(await updated.json());
    } catch(error) {
      setRequestError(error.message);
    } finally {
      setSending(false);
    }
  }
  const hierarchy=["state","district","complex","establishment","type"];
  function court(level,label){
    const index=hierarchy.indexOf(level);
    const parents=hierarchy.slice(0,index);
    const query=Object.fromEntries(parents.map(k=>[k,form[k]]));
    const enabled=parents.every(k=>form[k] || (k==="establishment" && form.flag==="N"));
    function choose(value){
      const next={...form};
      for(const child of hierarchy.slice(index+1))next[child]="";
      next[level]=value;
      if(index<=2){
        next.complexValue=level==="complex"?value:"";
        const [code,,flag]=next.complexValue.split("@");
        next.complex=code;
        next.flag=flag||"Y";
      }
      setForm(next);
    }
    if(level==="establishment" && form.flag==="N")return null;
    return <CourtSelect {...{level,label,query,enabled}} value={level==="complex"?form.complexValue:form[level]} onChange={choose}/>;
  }
  const elapsed=job.started?Math.max(0,Math.floor((job.ended||Date.now()/1000)-job.started)):0;
  const selected=form.capture_sections;
  const allSelected=selected.length===allSections.length;
  const scope=job.scrape_mode||(allSelected?"complete":`custom:${selected.join(",")}`);
  const completeLabel=scope==="complete"?"Complete cases":"Cases complete for mode";
  const completeCount=job.mode_complete??job.complete;
  const downloads=captureDownloads(scope);
  const pausePending=job.state==="Pausing";
  const paused=job.state==="Paused";
  const canPause=job.stage==="Case capture"&&(job.state==="Running"||pausePending||paused);
  function selectSections(sections){
    setForm(previous=>({...previous,capture_sections:sections}));
  }
  function clearSettings(){
    if(formDisabled)return;
    setForm(defaults);
    setStartingCase("");
    setLimit("");
    setLimitError("");
    setError("");
  }
  function configure(){
    location.hash="capture";
    requestAnimationFrame(()=>requestAnimationFrame(()=>document.getElementById("configuration")?.scrollIntoView()));
  }
  return <><header className="siteHead"><div className="headInner"><a href="#capture" className="brand">LeScrape<i aria-hidden="true"/></a><nav className="appNav"><a href="#capture" aria-current={view==="capture"?"page":undefined}>Capture</a><a href="#results" aria-current={view==="results"?"page":undefined}>Saved cases</a><a href="#sheet" aria-current={view==="sheet"?"page":undefined}>Spreadsheet</a></nav><button className="headerCta" onClick={configure}>Configure run ↗</button></div></header>{view!=="capture"?<Results sheet={view==="sheet"} job={job}/>:<main className="capturePage">

  <div className="layout">
  <form id="configuration" className="card" onSubmit={e=>{e.preventDefault();if(!formDisabled)post("/api/run",form);}}>
    <h2>Run configuration</h2>
    <fieldset className="configurationSection" disabled={formDisabled}>
      <legend>Court and case</legend>
      <div className="grid courtFields">
        {court("state","State")}{court("district","District")}{court("complex","Court complex")}{court("establishment","Establishment")}
      </div>
      <div className="caseFields">
        {court("type","Case type")}
        <label>Filing year
          <input value={form.year} placeholder="YYYY" inputMode="numeric" maxLength={4} pattern="[0-9]{4}" required
            onChange={event=>setForm(previous=>({...previous,year:event.target.value}))}/>
        </label>
        <label>Case status
          <select value={form.status} required onChange={event=>setForm(previous=>({...previous,status:event.target.value}))}>
            <option value="" disabled>Select status</option>
            {["Disposed","Pending","Both"].map(status=><option key={status}>{status}</option>)}
          </select>
        </label>
      </div>
    </fieldset>
    <details className="captureSelection">
      <summary><span className="selectionSummary"><strong>Case data to scrape</strong>
        <span>{allSelected?"All case data":`${selected.length} of ${allSections.length} selected`}</span></span></summary>
      <fieldset className="captureModes" aria-label="Select case data to scrape" disabled={formDisabled}>
        <label className="captureSelectAll">
          <input type="checkbox" checked={allSelected}
            ref={input=>{if(input)input.indeterminate=selected.length>0&&!allSelected;}}
            onChange={event=>selectSections(event.target.checked?allSections:[])}/>
          <strong>All case data</strong>
        </label>
        <div className="captureOptions">
          {Object.entries(captureSections).map(([id,label])=><label key={id}>
            <input type="checkbox" name="capture_sections" value={id} checked={selected.includes(id)}
              onChange={event=>selectSections(event.target.checked?[...selected,id]:selected.filter(section=>section!==id))}/>
            <span>{label}</span>
          </label>)}
        </div>
        <p className="captureHint">Basic case information is always included.</p>
        {!selected.length&&<p className="captureHint" role="status">Select at least one option to continue.</p>}
      </fieldset>
    </details>
    <fieldset className="configurationSection" disabled={formDisabled}>
      <legend>Save location</legend>
      <div className="saveFolder">
        <input name="output_directory" aria-label="Save folder for this run" value={form.output_directory}
          placeholder="Use default folder" spellCheck={false} aria-describedby="save-folder-help"
          onChange={event=>setForm(previous=>({...previous,output_directory:event.target.value}))}/>
        <button type="button" onClick={()=>setPickingFolder(true)}>Browse…</button>
      </div>
      <p className="captureHint folderHint" id="save-folder-help">
        {form.output_directory?"This run gets a new subfolder here.":job.default_output_directory||"V2/output"}
      </p>
    </fieldset>
    <div className="configurationActions">
      <button type="submit" disabled={formDisabled||!form.type||!/^\d{4}$/.test(form.year)||!form.status||!selected.length}>Find matching cases</button>
      <button type="button" className="ghost" disabled={formDisabled} onClick={clearSettings}>Clear</button>
    </div>
    {error&&<p role="alert">{error}</p>}
  </form>
  {pickingFolder&&<FolderPicker initialDirectory={form.output_directory}
    onClose={()=>setPickingFolder(false)}
    onChoose={directory=>{
      setForm(previous=>({...previous,output_directory:directory}));
      setPickingFolder(false);
    }}/>}
  <section className="monitor">
    <div className="monitorHead"><small>LIVE MONITOR</small><strong role="status">{offline?"Disconnected":job.state}</strong></div>
    <div className="monitorTitle">
      <h2>Run progress</h2>
      <button type="button" className="ghost" disabled={!canPause||sending||offline}
        onClick={()=>post("/api/pause",{control:job.control,paused:!pausePending&&!paused})}>
        {pausePending?"Keep running":paused?"Resume capture":"Pause capture"}
      </button>
    </div>
    {pausePending&&<p className="pauseNote">Finishing the current case before pausing.</p>}
    {paused&&<p className="pauseNote">Resume when you’re ready to capture the next case.</p>}
    <div className="count">{job.saved||0}<span> / {job.summary?.scheduled??job.limit??job.available??"—"}</span></div>
    <p>Cases saved</p>
    <progress value={job.saved||0} max={job.summary?.scheduled||job.limit||Number(form.limit)||1}/>
    <dl><div><dt>Capture mode</dt><dd>{captureLabel(scope)}</dd></div><div><dt>Elapsed time</dt><dd>{clock(elapsed)}</dd></div><div><dt>{completeLabel}</dt><dd>{completeCount||0}</dd></div><div><dt>Request ceiling</dt><dd>1 / sec</dd></div></dl>
  {offline&&<p role="alert">Connection to the dashboard was lost. Showing the last known status and retrying automatically.</p>}
  {job.progressError&&<p role="alert">{job.progressError}</p>}
  {job.directory&&<p className="path"><strong>Run folder</strong><br/>{job.directory}</p>}
  {job.events?.length>0&&<section className="issues" aria-label="Scraping issues"><h3>Run issues and recoveries</h3>
    {job.state==="Complete"&&<p><strong>Capture finished. {completeCount} cases complete for the selected mode.</strong></p>}
    <p role="status">{job.eventCount} events · Latest {job.events.length} shown</p><ol>{job.events.slice().reverse().map(event=><li key={event.id}>
    <strong>{event.level} · {event.stage}</strong> <time>{new Date(event.at*1000).toLocaleTimeString()}</time>
    {event.cnr&&<div>CNR {event.cnr}</div>}<div>{describeIssue(event)}</div>{describeIssue(event)!==event.message&&<details><summary>Technical details</summary>{event.message}</details>}</li>)}</ol></section>}
  {job.available!=null&&<p>{job.available.toLocaleString()} matching cases available</p>}
  {job.state==="Cancelled"&&<p>Search cancelled. Update the run settings to search again.</p>}
  {job.starting_case&&<p>Starting case <strong>{job.starting_case}</strong></p>}
  {job.state==="Choose limit"&&<form className="captcha" onSubmit={e=>{
    e.preventDefault();
    post("/api/limit",{selection:job.selection,limit:Number(limit),starting_case:startingCase});
  }}>
    <label>Starting case (optional)
      <input value={startingCase} maxLength={100} placeholder="CNR or case number, e.g. O.S./6/2023"
        aria-describedby="starting-case-help" onChange={event=>setStartingCase(event.target.value)}/>
    </label>
    <p className="captureHint" id="starting-case-help">Leave blank to start at the first result. The starting case counts toward the limit.</p>
    <label>Cases to capture (1–{job.available.toLocaleString()})<input type="number" required min="1" max={job.available} step="1" value={limit} onChange={e=>setLimit(e.target.value)}/></label>
    {limitError&&<p role="alert">{limitError}</p>}
    <div className="limitActions">
      <button type="submit" disabled={sending||offline}>Run scraper</button>
      <button type="button" className="ghost" disabled={sending||offline}
        onClick={()=>post("/api/cancel-search",{selection:job.selection})}>Cancel and edit settings</button>
    </div>
  </form>}
  {job.state==="Awaiting CAPTCHA"&&<form className="captcha" onSubmit={e=>{e.preventDefault();post("/api/captcha",{challenge:job.challenge,text:answer});}}><label>Enter the portal CAPTCHA<img alt="Portal CAPTCHA" src={"data:image/png;base64,"+job.image}/><input required pattern="[A-Za-z0-9]{6}" maxLength="6" value={answer} onChange={e=>setAnswer(e.target.value)}/></label><button disabled={sending}>Submit answer</button></form>}
  {job.scrape_mode==="complete"&&["Partial","Complete"].includes(job.state)&&job.complete>0&&
    <SaveRun key={job.directory} run={job.directory.split(/[\\/]/).pop()}/>}
  {["Partial","Complete"].includes(job.state)&&<div className="downloads">{downloads.map(name=><a href={"/download/"+name} key={name}>{name}</a>)}</div>}{job.directory&&<a className="sheetLink" href="#sheet">View run spreadsheet</a>}{job.error&&<p role="alert">{job.error}</p>}</section></div>
  <section className="metrics" aria-label="Current run statistics">{[
    ["Cases available",job.available??"—"],["Cases captured",job.saved??"—"],[completeLabel,completeCount??"—"],
    ["Elapsed time",clock(elapsed)],["Request ceiling","1 / sec"]
  ].map(([label,value])=><div key={label}><small>{label}</small><strong>{value}</strong></div>)}</section>
  </main>}</>;
}
createRoot(document.getElementById("root")).render(<App/>);
