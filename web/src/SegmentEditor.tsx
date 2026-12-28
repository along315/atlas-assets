import { useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react"
import { ArrowLeft, Plus, Scissors, Trash2 } from "lucide-react"
import { Preview, timecode, type Asset } from "./AssetMedia"
import { useQuery, Waiting } from "./AssetUI"

export type WindowSpec = {start_sec:number; end_sec:number; title:string; retrieval_text:string}
type Draft = {key:number;start_sec:string;end_sec:string;title:string;retrieval_text:string}
type Props = {asset:Asset; save:(segments:WindowSpec[])=>void; back:()=>void; busy:boolean; dirty:()=>void; conflict:boolean}

/** 装载完整的同源清单，防止只发一段覆盖其余素材。参数为素材、提交/返回/修改函数及锁标志，返回编辑页，加载失败可重试。 */
export default function SegmentEditor(props:Props) {
  const data = useQuery<{items:Asset[]}>("/api/assets/"+encodeURIComponent(props.asset.id)+"/segments")
  return !data.data ? <Waiting {...data}/> : <SegmentForm {...props} original={data.data.items}/>
}

/** 将已有片段转换为可逐字编辑的输入值。参数 item 为素材、index 为数字序号，返回表单行，无异常。 */
function draft(item:Asset,index:number):Draft {
  return {key:index, start_sec:String(item.start_sec), end_sec:String(item.end_sec), title:item.title, retrieval_text:item.retrieval_text}
}

/** 校验原片时间轴。参数 rows 为表单行、duration 为原片秒数，返回首个问题或空字符串，无异常。 */
function validate(rows:Draft[],duration:number) {
  let last = 0
  for (const [i,row] of rows.entries()) {
    const start = Math.round(Number(row.start_sec)*1000)
    const end = Math.round(Number(row.end_sec)*1000)
    const label = "第 "+(i+1)+" 段"
    if (!row.start_sec || !row.end_sec || !Number.isFinite(start+end) || start<0 || end>Math.round(duration*1000) || start>=end) return label+"的起止时间无效或超出片长。"
    if (start<last) return label+"与上一段重叠或顺序不正确。"
    if (!row.title.trim() || !row.retrieval_text.trim()) return label+"需要标题和检索文本。"
    last = end
  }
  return ""
}

/** 提供真实片段预览、分段轨道和整组替换确认。参数为编辑器控制信息与原始片段数组，返回分段表单，错误留在当前步骤。 */
function SegmentForm({asset,save,back,busy,dirty,original,conflict}:Props & {original:Asset[]}) {
  const [rows,setRows] = useState(original.map(draft))
  const [serial,setSerial] = useState(original.length)
  const [active,setActive] = useState(asset)
  const [confirm,setConfirm] = useState(false)
  const error = validate(rows,asset.duration_sec)
  const baseline = original.find(/** 核验当前操作的片段。参数为素材，返回是否同一标识，无异常。 */
    row=>row.id===asset.id)
  const stale = !baseline || baseline.version!==asset.version || conflict
  /** 更新单个表单项。参数 event 为输入框变更事件，无返回值及异常。 */
  function update(event:ChangeEvent<HTMLInputElement>) {
    const {name,value,dataset} = event.currentTarget
    const index = Number(dataset.index)
    const next = rows.slice()
    next[index]={...next[index],[name]:value}
    setRows(next);dirty();setConfirm(false)
  }
  /** 尝试将新片段放入首个空隙。无参数、返回值及异常。 */
  function add() {
    const next = rows.slice()
    let start = 0
    let i = 0
    // 已剪片段之间允许空档，优先填入空档可避免默认生成与尾段重叠的区间。
    while (i<rows.length && Number(rows[i].start_sec)<=start) {
      start = Number(rows[i].end_sec)
      i++
    }
    const end = Math.min(start+10, i<rows.length ? Number(rows[i].start_sec) : asset.duration_sec)
    next.splice(i,0,{key:serial,start_sec:start<end?String(start):"",end_sec:start<end?String(end):"",title:"",retrieval_text:""})
    setSerial(serial+1);setRows(next);dirty();setConfirm(false)
  }
  /** 移除指定片段。参数 event 为行按钮事件，无返回值及异常。 */
  function remove(event:MouseEvent<HTMLButtonElement>) {
    const next=rows.slice()
    next.splice(Number(event.currentTarget.value),1)
    setRows(next);dirty();setConfirm(false)
  }
  /** 预览已有可访问的片段。参数 event 为预览按钮事件，无返回值及异常。 */
  function preview(event:MouseEvent<HTMLButtonElement>) {setActive(original[Number(event.currentTarget.value)])}
  /** 先确认替换范围再全量提交。参数 event 为表单事件，无返回值。验证错误阻止提交。 */
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (error || stale || busy) return
    if (!confirm) {setConfirm(true);return}
    save(rows.map(/** 提取后端允许的字段。参数为草稿行，返回分段结构，无异常。 */
      row=>({start_sec:Number(row.start_sec), end_sec:Number(row.end_sec), title:row.title.trim(),retrieval_text:row.retrieval_text.trim()})))
  }
  return <form className="stack" onSubmit={submit}>
    <div className="between"><button type="button" onClick={back} disabled={busy} className="link"><ArrowLeft/>返回详情</button>
      <span>原片时长 <strong className="timecode">{timecode(asset.duration_sec)}</strong></span></div>
    <div className="am-columns">
      <Preview key={active.id} item={active}/>
      <div className="stack"><h3>现有片段 · {original.length}</h3>
        {original.map(/** 绑定已保存的片段。参数为素材及数字序号，返回预览按钮，无异常。 */
          (item,i)=><button key={item.id} value={i} type="button" aria-pressed={item.id===active.id} onClick={preview} className="am-sibling">
            <span className="timecode">{timecode(item.start_sec)} – {timecode(item.end_sec)}</span><span className="truncate">{item.title}</span>
          </button>)}
      </div>
    </div>
    <div className="am-rail" aria-label="拟提交的片段时间轴" role="img">
      {rows.map(/** 按原片比例定位有效区间。参数为草稿行及数字序号，返回轨道图块或空节点，无异常。 */
        (row,i)=>{
          const start=Number(row.start_sec),end=Number(row.end_sec)
          return start>=0 && start<end && end<=asset.duration_sec ? <span key={row.key} title={row.title} style={{left:100*start/asset.duration_sec+"%",width:100*(end-start)/asset.duration_sec+"%"}}>{i+1}</span> : null
        })}
    </div>
    {rows.map(/** 编辑每条时间窗。参数为草稿行及数字序号，返回表单组，无异常。 */
      (row,i)=><fieldset className="am-cut" key={row.key} disabled={busy}>
        <legend>片段 {i+1}</legend>
        <label className="field">起点（秒）<input required type="number" step=".001" min="0" max={asset.duration_sec} name="start_sec" data-index={i} value={row.start_sec} onChange={update}/></label>
        <label className="field">终点（秒）<input required type="number" step=".001" min=".001" max={asset.duration_sec} name="end_sec" data-index={i} value={row.end_sec} onChange={update}/></label>
        <label className="field">标题<input name="title" maxLength={200} required data-index={i} value={row.title} onChange={update}/></label>
        <label className="field">检索文本<input name="retrieval_text" required maxLength={2000} data-index={i} value={row.retrieval_text} onChange={update}/></label>
        <button type="button" className="icon-btn danger" aria-label={"移除片段 "+(i+1)} disabled={rows.length===1} value={i} onClick={remove}><Trash2/></button>
      </fieldset>)}
    {stale ? <p role="alert" className="notice danger">分段基准已变化，请返回详情刷新。</p> : error && <p className="error" role="alert">{error}</p>}
    {confirm && <p className="notice warning" role="alert">将以 {rows.length} 个片段替换以上 {original.length} 个同源片段。发生变更的整组旧片段将失效，新片段需重新审核。</p>}
    <div className="between"><button type="button" onClick={add} disabled={busy || rows.length>=32}><Plus/>添加片段</button>
      <button className={confirm?"primary danger":"primary"} disabled={!!error || busy || stale}><Scissors/>{busy?"正在处理…":confirm?"确认替换分段":"保存分段"}</button></div>
  </form>
}
