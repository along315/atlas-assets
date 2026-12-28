import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react"
import { AudioLines, DatabaseZap, RefreshCw, ScanText, Sparkles } from "lucide-react"
import { api } from "./api"
import { failure, Pages, params, useQuery, Waiting } from "./AssetUI"
import { enhancementSources, kinds, StatusLabel, type Asset, type Capabilities, type Collection } from "./AssetMedia"

export const methods = {reindex:"重建向量索引",default:"默认增强",ocr:"文字识别",vision:"文字与视觉识别",transcribe:"语音转写与摘要"}
export type Method = keyof typeof methods
type Row = {id:string;ok:boolean;version:number;error:string}
type Props = {
  edit:boolean
  capabilities:{data?:Capabilities;error?:string;retry:()=>void}
  epoch:number
  product:string
  open:(id:string)=>void
  changed:(id:string,mutated:boolean)=>void
}

/** 按目标 Method 和 Capabilities 配置判断入口可用性，返回布尔值，无法判断时禁用，无异常。 */
export function configured(method:Method, caps?:Capabilities):boolean {
  if (!caps || !caps.embedding.configured || (caps.production && caps.embedding.kind!=="provider")) return false
  if (method==="ocr") return caps.ocr
  if (method==="vision") return caps.ocr && caps.vision
  if (method==="transcribe") return caps.asr!=="unconfigured" && caps.summary
  return method==="reindex" || (Boolean(caps.enhancement) && caps.enhancement!=="unconfigured")
}

/** 判断素材 Asset 是否与目标 Method 匹配。返回布尔值，正在处理或已失效的素材不可重复提交，无异常。 */
function applicable(item:Asset, method:Method):boolean {
  if (item.status==="retired" || item.sync_status==="pending" || item.enhancement_status==="running") return false
  if (method==="ocr" || method==="vision") return item.kind==="image"
  if (method==="transcribe") return item.kind==="video"
  return true
}

/** 展示 Capabilities 配置状态。参数为服务端配置和刷新函数，返回 JSX，不发起模型调用，无异常。 */
function Configuration({info,retry}:{info:Capabilities;retry:()=>void}) {
  const provider = info.embedding.kind==="offline" ? "离线特征" : "向量服务"
  const asr = {vosk:"本地 Vosk",provider:"语音服务",unconfigured:"未配置"}[info.asr]
  return <section className="panel stack">
    <div className="panel-head">
      <h2><DatabaseZap/>处理配置 <span className="badge neutral">{info.production?"生产环境":"非生产环境"}</span></h2>
      <button onClick={retry} className="small"><RefreshCw/>刷新配置</button>
    </div>
    <div className="am-capabilities">
      <div><DatabaseZap/><span>检索向量</span><strong>{provider} · {info.embedding.configured?"已配置":"未配置"}</strong>
        <small>{info.embedding.model || "未指定模型"} · {info.embedding.dimensions} 维</small></div>
      <div><ScanText/><span>图片处理</span><strong>OCR · {info.ocr?"已配置":"未配置"}</strong><small>视觉识别 · {info.vision?"已配置":"未配置"}</small></div>
      <div><AudioLines/><span>语音处理</span><strong>{asr}</strong><small>视频摘要 · {info.summary?"已配置":"未配置"}</small></div>
      <div><Sparkles/><span>默认增强</span><strong>{enhancementSources[info.enhancement] || (info.enhancement==="unconfigured"?"未配置":info.enhancement) || "未配置"}</strong><small>配置状态不代表调用成功</small></div>
    </div>
    {info.issues.map(/** 接收配置问题字符串和序号，返回警告 JSX，无异常。 */
      (issue,index)=><div key={index} className="notice warning">{issue}</div>)}
  </section>
}

/** 渲染 Props 指定的加工队列、版本和逐项回执。返回 JSX，失败保留选择，批次不会自动重放。 */
export default function AssetProcessing({edit,capabilities,epoch,product,open,changed}:Props) {
  const [filters,setFilters] = useState({product_id:product,kind:"",q:""})
  const [offset,setOffset] = useState(0)
  const [method,setMethod] = useState<Method>("reindex")
  const [force,setForce] = useState(false)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState("")
  const [results,setResults] = useState<Row[]>([])
  const [selection,setSelection] = useState(new Map<string,number>())
  const request = useRef<AbortController | null>(null)
  const cap = capabilities.data
  const list = useQuery<Collection>("/api/assets?"+params({...filters,limit:16,offset}),epoch)
  const rows = list.data?.items ?? []
  const eligible:Asset[] = []
  const selected:string[] = []
  for (const item of rows) {
    if (!applicable(item,method)) continue
    eligible.push(item)
    if (selection.get(item.id)===item.version) selected.push(item.id)
  }
  const valid = configured(method,cap)
  /** 离开页面后停止等待本批响应，无参数，返回清理方法，无异常。 */
  function watch() {
    /** 取消浏览器请求，无参数、返回值或异常，不伪造服务端取消结果。 */
    function release() {request.current?.abort()}
    return release
  }
  useEffect(watch,[])
  /** 切换数字偏移量，避免跨页沿用隐藏勾选项，无返回值或异常。 */
  function move(next:number) {setOffset(next);setSelection(new Map());setError("")}
  /** 从表单事件读取商品、类型、关键词，返回空值，无异常。 */
  function filter(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setFilters({product_id:String(form.get("product_id")).trim(),kind:String(form.get("kind")),q:String(form.get("q")).trim()})
    move(0)
    list.retry()
  }
  /** 读取选择框事件并重置与方式关联的选择，无返回值或异常。 */
  function choose(event:ChangeEvent<HTMLSelectElement>) {
    setMethod(event.target.value as Method)
    setSelection(new Map())
    setForce(false)
    setResults([])
  }
  /** 读取强制重扫复选框事件，无返回值或异常。 */
  function toggleForce(event:ChangeEvent<HTMLInputElement>) { setForce(event.target.checked) }
  /** 读取当前素材行的复选框事件，以编号和版本绑定选择，无返回值或异常。 */
  function toggle(event:ChangeEvent<HTMLInputElement>) {
    const next = new Map(selection)
    const input = event.currentTarget
    if (input.checked) next.set(input.value,Number(input.dataset.version))
    else next.delete(input.value)
    setSelection(next)
  }
  /** 根据按钮事件选择当前页全部或需要处理的行，不扩大到其他页，无返回值或异常。 */
  function mark(event:MouseEvent<HTMLButtonElement>) {
    const next = new Map<string,number>()
    for (const item of eligible) {
      const needsWork = method==="reindex" ? item.index_current===false : item.enhancement_status==="failed"
      if (event.currentTarget.value==="all" || (event.currentTarget.value==="failed" && needsWork)) next.set(item.id,item.version)
    }
    setSelection(next)
  }
  /** 读取行按钮事件，交给父级查看实际详情，无返回值或异常。 */
  function inspect(event:MouseEvent<HTMLButtonElement>) {open(event.currentTarget.value)}
  /** 对本页已选择且版本未变的记录发起一次处理，无参数，返回 Promise<void>，HTTP 失败提示回查。 */
  async function run():Promise<void> {
    if (busy || !edit || !valid || !selected.length || request.current) return
    const controller = new AbortController()
    request.current=controller
    setError("");setBusy(true);setResults([])
    try {
      const response = await api<{items:Row[]}>("/api/assets/rescan",{
        method:"POST",body:JSON.stringify({ids:selected,method,force}),
        signal:AbortSignal.any([controller.signal,AbortSignal.timeout(600000)]),
      })
      if (controller.signal.aborted) return
      setResults(response.items)
      const failed = new Map<string,number>()
      for (const row of response.items) if (!row.ok) failed.set(row.id,row.version)
      setSelection(failed)
    } catch (cause) {
      if (!controller.signal.aborted) setError(failure(cause)+" 请核对最新版本后重试未完成项。")
    } finally {
      request.current=null
      if (!controller.signal.aborted) {
        setBusy(false)
        // 回扫可能部分成功，必须重取每一行，不能把同一批次全部标成成功。
        changed("",true)
      }
    }
  }
  return <>
    <div className="page-head"><div><h1>加工与索引</h1><p>核对识别方式与素材版本，按当前商品或类型批量处理。</p></div></div>
    {cap ? <Configuration info={cap} retry={capabilities.retry}/> : <Waiting {...capabilities}/>}
    <section className="panel stack">
      <div className="panel-head"><h2>素材回扫</h2><button disabled={busy} onClick={list.retry}><RefreshCw/>刷新清单</button></div>
      <form className="toolbar" onSubmit={filter}>
        <input aria-label="商品编码" name="product_id" placeholder="商品编码" maxLength={80} disabled={busy} defaultValue={product}/>
        <input aria-label="加工关键词" name="q" placeholder="标题或维护人" maxLength={200} disabled={busy}/>
        <select name="kind" aria-label="素材类型" disabled={busy}><option value="">全部类型</option>
          <option value="image">图片</option><option value="video">视频</option><option value="text">文本</option></select>
        <button disabled={busy}>筛选</button>
      </form>
      {edit && <div className="toolbar">
        <select aria-label="处理方式" value={method} disabled={busy} onChange={choose}>
          {(Object.keys(methods) as Method[]).map(/** 接收处理方式键，返回该配置的选项，无异常。 */
            key=><option key={key} value={key} disabled={!configured(key,cap)}>{methods[key]}</option>)}
        </select>
        <label className="check"><input type="checkbox" checked={force} onChange={toggleForce} disabled={busy}/>强制重扫</label>
        <button disabled={!valid || busy || !eligible.length} onClick={mark} value="all">全选本页可用项</button>
        <button disabled={!valid || busy || !eligible.length} onClick={mark} value="failed">{method==="reindex"?"选择过期索引":"选择增强失败项"}</button>
        <button className="link" disabled={busy || !selection.size} value="none" onClick={mark}>清空</button>
        <button className="primary" disabled={!valid || busy || !selected.length} onClick={run}>{busy?"处理中…":"执行回扫（"+selected.length+"）"}</button>
      </div>}
      {error && <div role="alert" className="notice danger">{error}</div>}
      {results.length>0 && <details open><summary>本批回执 · {results.length} 项</summary>
        {results.map(/** 接收一条后端回执，返回编号、版本和状态元素，无异常。 */
          row=><div key={row.id} className="row"><button disabled={busy} className="link mono" value={row.id} onClick={inspect}>{row.id}</button>
            <small>v{row.version}</small><span className={row.ok?"badge success":"error"}>{row.ok?"已完成":row.error || "未完成"}</span></div>)}
      </details>}
      {!list.data ? <Waiting {...list}/> : <>
        <div className="table-wrap"><table><thead><tr>{edit && <th>选用</th>}<th>素材</th><th>状态</th><th>索引模型</th><th>增强</th></tr></thead>
          <tbody>{rows.map(/** 接收真实 Asset 数据，返回对应版本清单行，无异常。 */
            item=><tr key={item.id}>
              {edit && <td><input type="checkbox" aria-label={"选择 "+item.title} value={item.id} data-version={item.version}
                checked={selected.includes(item.id)} disabled={!valid || !applicable(item,method) || busy} onChange={toggle}/></td>}
              <td className="wrap"><button value={item.id} className="link" disabled={busy} onClick={inspect}>{item.title}</button>
                <div><small>{item.product_id} · {kinds[item.kind].title} · v{item.version}</small></div></td>
              <td><StatusLabel status={item.status}/></td><td className="wrap">{item.index_model || "未记录"}
                <div><small>{item.index_current===true?"匹配当前模型":item.index_current===false?"需重建":"未核对"}</small></div></td>
              <td className="wrap">{item.enhancement_error || enhancementSources[item.enhancement_mode] || item.enhancement_mode || "未增强"}</td>
            </tr>)}</tbody></table></div>
        {!rows.length && <div className="empty">当前条件没有素材</div>}
        {!busy && <Pages total={list.data.total} limit={16} offset={offset} move={move}/>}
      </>}
    </section>
  </>
}
