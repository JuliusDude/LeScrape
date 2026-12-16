import React, {useEffect, useRef, useState} from "react";

export default function FolderPicker({initialDirectory, onChoose, onClose}){
  const dialog=useRef(null);
  const [directory,setDirectory]=useState(initialDirectory);
  const [response,setResponse]=useState(null);

  useEffect(()=>{
    dialog.current.showModal();
  },[]);
  useEffect(()=>{
    const controller=new AbortController();
    async function load(){
      try {
        const result=await fetch("/api/folders",{
          method:"POST",
          headers:{"Content-Type":"application/json"},
          body:JSON.stringify({directory}),
          signal:controller.signal,
        });
        const data=await result.json();
        if(!result.ok)throw Error(data.error);
        setResponse({directory,data});
      } catch(error) {
        if(!controller.signal.aborted)setResponse({directory,error:error.message||"Could not list folders."});
      }
    }
    load();
    return ()=>controller.abort();
  },[directory]);

  const current=response?.directory===directory?response:null;
  const data=current?.data;
  return <dialog className="folderPicker" ref={dialog} aria-labelledby="folder-picker-title"
    onCancel={event=>{event.preventDefault();onClose();}}>
    <h2 id="folder-picker-title">Choose a save folder</h2>
    <div className="folderPlaces">
      <button type="button" onClick={()=>setDirectory("")}>Default folder</button>
      <button type="button" disabled={!data?.parent} onClick={()=>setDirectory(data.parent)}>Up one folder</button>
      {data?.drives.map(drive=><button type="button" key={drive} onClick={()=>setDirectory(drive)}>{drive}</button>)}
    </div>
    <p className="folderPath" aria-live="polite">{data?.directory||directory}</p>
    {current?.error?<p role="alert">{current.error}</p>:!data?<p role="status">Loading folders…</p>:
      <ul className="folderList" aria-label="Subfolders">
        {data.folders.length?data.folders.map(folder=><li key={folder.path}>
          <button type="button" onClick={()=>setDirectory(folder.path)}>{folder.name}</button>
        </li>):<li>No subfolders</li>}
      </ul>}
    <div className="folderActions">
      <button type="button" onClick={onClose}>Cancel</button>
      <button type="button" disabled={!data} onClick={()=>onChoose(data.directory)}>Choose this folder</button>
    </div>
  </dialog>;
}
