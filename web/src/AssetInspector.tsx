import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react"
import { Check, CircleOff, CloudUpload, FilePlus2, PencilLine, RefreshCw, RotateCcw, Save, Scissors, Sparkles, Undo2 } from "lucide-react"
import { api, ApiError, type User } from "./api"
import { dateText, Dialog, failure, useQuery, Waiting } from "./AssetUI"
import { enhancementSources, kinds, Preview, StatusLabel, timecode, type Asset, type Capabilities } from "./AssetMedia"
import { configured, methods, type Method } from "./AssetProcessing"
import SegmentEditor, { type WindowSpec } from "./SegmentEditor"

type Inspector = {
  id:string;user:User;edit:boolean;review:boolean;close:()=>void;changed:(id:string,mutated?:boolean)=>void;epoch:number;capabilities?:Capabilities
}
type Command = "edit"|"segments"|"approve"|"reject"|"withdraw"|"sync"|"enhance"|"reindex"|"new"
type Mode = Command|"detail"
const titles = {detail:"素材详情",edit:"编辑素材",new:"添加素材",segments:"视频分段",approve:"批准发布",reject:"驳回素材",withdraw:"撤回素材",sync:"回流至对话工坊",enhance:"增强检索",reindex:"重建索引"}
const enhancements = {idle:"未增强",running:"增强中",done:"已增强",failed:"增强失败"}
const transfers = {idle:"未回流",pending:"回流中",sent:"已回流",failed:"回流失败"}

/** 为同一份手工上传的重试保留来源编号。无参数，返回十六进制随机字符串。随机源不可用时由浏览器抛出异常。 */
function externalId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  let id = ""
  for (const b of bytes) id+=b.toString(16).padStart(2,"0")
  return id
}

/** 在单个原生模态内切换详情与编辑，维持审批版本。参数为编号、身份、权限、刷新序号及回调，返回素材工作区，请求失败可重试。 */
export default function AssetInspector({id,user,edit,review,close,changed,epoch,capabilities}:Inspector) {
  const [mode,setMode] = useState<Mode>(id==="new"?"new":"detail")
  const [busy,setBusy] = useState(false)
  const [preparing,setPreparing] = useState(false)
  const [method,setMethod] = useState<Method>("default")
  const [force,setForce] = useState(false)
  const writing = useRef(false)
  const [error,setError] = useState("")
  const [conflict,setConflict] = useState(false)
  const [notice,setNotice] = useState("")
  const [dirty,setDirty] = useState(false)
  const [external] = useState(externalId)
  const root = useRef<HTMLDivElement>(null)
  const path = "/api/assets/"+encodeURIComponent(id)
  const result = useQuery<Asset>(id==="new"?null:path,epoch)
  const item = result.data
  const current = item && item.status!=="retired"
  const pending = item && (item.sync_status==="pending" || item.enhancement_status==="running")
  const ready = configured("reindex",capabilities)
  /** 只在详情页复核后端已占用的任务，不在编辑表单内替换当前基准版本。无参数，返回可选清理函数，无异常。 */
  function watchProcessing() {
    if (!pending || busy || mode!=="detail") return
    const timer = window.setTimeout(result.retry,4000)
    /** 清理未执行的读取，无参数、返回值或异常。 */
    function stop() {window.clearTimeout(timer)}
    return stop
  }
  useEffect(watchProcessing,[pending,busy,mode,item?.version,id])
  /** 读取增强方式选择事件，无返回值或异常。 */
  function pickMethod(event:ChangeEvent<HTMLSelectElement>) {setMethod(event.target.value as Method);setForce(false)}
  /** 读取重扫复选框事件，无返回值或异常。 */
  function pickForce(event:ChangeEvent<HTMLInputElement>) {setForce(event.target.checked)}
  /** 移动到弹窗开头。无参数、返回值及异常。 */
  function top() { root.current?.parentElement?.scrollTo(0,0) }
  /** 保护尚未提交的人工修改。无参数，返回是否可切换的布尔值，无异常。 */
  function mayLeave() { return !preparing && !busy && (!dirty || window.confirm("放弃未保存的修改？")) }
  /** 关闭当前素材。无参数、返回值及异常。 */
  function dismiss() { if (mayLeave()) close() }
  /** 标记编辑。无参数、返回值及异常。 */
  function touch() {setDirty(true)}
  /** 重置上一个表单的状态。参数 next 是模式枚举，无返回值及异常。 */
  function show(next:Mode) {
    setMode(next);setDirty(false);setError("");setConflict(false);setNotice("");top()
  }
  /** 离开表单。无参数、返回值及异常。 */
  function back() { if (mayLeave()) show("detail") }
  /** 切换操作。参数 event 为带动作标识的按钮事件，无返回值及异常。 */
  function action(event:MouseEvent<HTMLButtonElement>) {
    const next = event.currentTarget.value as Command
    if (next==="sync" || next==="reindex") void send(next,{})
    else if (next==="enhance") void send(next,{method,force})
    else show(next)
  }
  /** 重新读取最新服务器版本。无参数、返回值及异常。 */
  function reload() { if (mayLeave()) {show("detail");changed(id)} }
  /** 写入后按返回的编号读取真实状态。参数 cmd 为操作类型，body 为字段、文件或分段清单，返回空任务。捕获版本与服务错误。 */
  async function send(cmd:Command,body:FormData|Record<string,unknown>) {
    if (busy || preparing || writing.current || (cmd!=="new" && !item)) return
    writing.current=true
    setBusy(true)
    setNotice("")
    setError("")
    setConflict(false)
    try {
      const decision = ["approve","reject","withdraw"].includes(cmd)
      const route = cmd==="new" ? "/api/assets/import" : cmd==="edit"?path:path+"/"+(decision?"review":cmd)
      const payload = body instanceof FormData ? body : JSON.stringify({...body,version:item?.version,...(decision?{action:cmd}:{})})
      const response = await api<(Asset & {duplicate?:boolean}) | {items:Asset[]}>(route,{method:cmd==="edit"?"PATCH":"POST",body:payload,signal:AbortSignal.timeout(330000)})
      const updated = "items" in response ? response.items[0] : response
      if (!updated?.id) throw new Error("没有取得素材编号，请重新读取。")
      show("detail")
      if ("items" in response) setNotice("当前同源片段共 "+response.items.length+" 段，已打开第一段。")
      else if (cmd==="new") setNotice(response.duplicate?"来源已登记，已打开已有素材。":"素材已添加至审核队列。")
      else if (cmd==="edit") setNotice(response.version===item?.version?"内容未变化。":"修改已保存，请重新审核。")
      else if (cmd==="reindex" && updated.index_current) setNotice("已按当前模型重建索引。")
      else if (cmd==="enhance" && updated.enhancement_status==="done") setNotice("检索内容已增强。")
      else if (cmd==="sync" && updated.sync_status==="sent") setNotice("已提交至对话工坊待审区。")
      else if (decision) setNotice(({approve:"已批准发布。",withdraw:"已撤回。",reject:"已驳回。"} as Record<string,string>)[cmd])
      setMethod("default");setForce(false)
      changed(updated.id,true)
    } catch(cause) {
      setError(failure(cause))
      setConflict(cmd!=="new" && (!(cause instanceof ApiError) || [0,409,503,504].includes(cause.status)))
      top()
    } finally { writing.current=false;setBusy(false) }
  }
  /** 收集人工字段。参数 event 为表单事件，无返回值。文件和标签校验失败在本地显示。 */
  function save(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    if (mode==="edit" || mode==="new") {
      const product=String(form.get("product_id")??"").trim()
      if (!product) {setError("请填写商品编码。");top();return}
      form.set("product_id",product)
    }
    if (mode==="new") {
      const file = form.get("file")
      // 没有选择文件时浏览器仍会给一个空文件对象，需移除该部分才能导入纯文字。
      if (!(file instanceof File) || !file.name) form.delete("file")
      else if (file.size>64*1024*1024 || !file.size) {setError("请选用非空且不超过 64 MiB 的文件。");top();return}
      form.set("source","manual")
      form.set("external_id",external)
      void send("new",form)
    } else if (mode==="edit") {
      const tags = String(form.get("tags")).split(/[,，]/).map(/** 删除标签两侧空白。参数与返回均为字符串，无异常。 */
        value=>value.trim()).filter(Boolean)
      void send("edit",{...Object.fromEntries(form),tags})
    } else if (mode==="approve" || mode==="withdraw" || mode==="reject") void send(mode,{note:String(form.get("note")??"").trim()})
  }
  /** 保存全量分段。参数 segments 为片段时间与人工检索信息数组，无返回值，异步错误由提交器处理。 */
  function split(segments:WindowSpec[]) {void send("segments",{segments})}
  /** 打开同源片段。参数 event 为带编号的按钮事件，无返回值及异常。 */
  function select(event:MouseEvent<HTMLButtonElement>) {setMethod("default");setForce(false);show("detail");changed(event.currentTarget.value)}
  const formFooter = <div className="form-actions full">
    <button type="button" onClick={mode==="new"?dismiss:back} disabled={busy}>取消</button>
    <button className={mode==="withdraw"||mode==="reject"?"primary danger":"primary"} disabled={busy || conflict || (!ready && ["new","edit","approve"].includes(mode))}>
      {mode==="new"?<FilePlus2/>:mode==="edit"?<Save/>:<Check/>}
      {busy?"正在提交…":mode==="new"?"添加并送审":mode==="edit"?"保存修改":"确认"+titles[mode]}
    </button>
  </div>
  return <Dialog title={titles[mode]} close={dismiss} locked={busy || preparing}>
    <div className="am-inspector stack" ref={root}>
      {notice && <div role="status" className="notice success">{notice}</div>}
      {error && <div role="alert" className="notice danger">{error}{conflict && <button onClick={reload}><RefreshCw/>读取最新版本</button>}</div>}
      {mode!=="new" && !item ? <Waiting {...result}/> :
        mode==="new" || mode==="edit" ? <form onSubmit={save} onChange={touch} className="form-grid">
          {mode==="new" && <label className="field full">媒体文件（留空添加文本）<input type="file" name="file" accept="image/png,image/jpeg,image/webp,video/mp4,video/webm"/><small>PNG、JPEG、WebP、MP4 或 WebM · 最大 64 MiB</small></label>}
          <label className="field full">标题<input name="title" required maxLength={200} defaultValue={item?.title}/></label>
          <label>商品编码<input required name="product_id" maxLength={80} pattern=".*\S.*" defaultValue={item?.product_id??""}/></label>
          <label>分类<input required name="category" maxLength={80} defaultValue={item?.category??"通用"}/></label>
          <label>责任人<input required name="owner" maxLength={100} defaultValue={item?.owner??user.name}/></label>
          <label>维护人<input required name="maintainer" maxLength={100} defaultValue={item?.maintainer??user.name}/></label>
          <label className="field full">标签<input name="tags" defaultValue={item?.tags.join("，")} placeholder="用逗号分隔，最多 30 个"/></label>
          <label className="field full">对客描述<textarea required name="description" maxLength={6000} rows={3} defaultValue={item?.description}/></label>
          <label className="field full">人工检索文本<textarea required name="retrieval_text" maxLength={2000} rows={3} defaultValue={item?.retrieval_text} placeholder="这份素材可以回答哪些问题？"/></label>
          {formFooter}
        </form> : item && mode==="segments" ?
          <SegmentEditor capabilities={capabilities} preparing={setPreparing} asset={item} save={split} back={back} busy={busy} dirty={touch} conflict={conflict}/> :
        item && mode!=="detail" ? <form className="stack" onSubmit={save} onChange={touch}>
          <div className="inset"><strong>{item.title}</strong><p>{item.product_id} · v{item.version}</p></div>
          <label>审核意见（选填）<textarea name="note" maxLength={500} rows={3}/></label>{formFooter}
        </form> : item && <>
          <div className="between">
            <div><div className="actions"><StatusLabel status={item.status}/><small>{kinds[item.kind].title} · {item.product_id} · v{item.version}</small></div>
              <h2 className="am-heading">{item.title}</h2></div>
            <div className="actions">
              <button className="icon-btn" aria-label="刷新详情" onClick={reload} disabled={busy}><RefreshCw/></button>
              {edit && current && <button onClick={action} value="edit" disabled={busy}><PencilLine/>编辑</button>}
              {review && current && <>
                {item.status==="approved" ? <button className="danger" value="withdraw" onClick={action} disabled={busy}><Undo2/>撤回</button>:<>
                  {item.status==="pending" && <button className="danger" value="reject" onClick={action} disabled={busy}><CircleOff/>驳回</button>}
                  <button className="primary" value="approve" onClick={action} disabled={busy || !ready}><Check/>批准发布</button>
                </>}
              </>}
            </div>
          </div>
          {busy && <div className="notice info" role="status">正在处理，请稍候…</div>}
          <div className="am-columns">
            <div className="stack">
              <Preview key={item.id+":"+item.version} item={item}/>
              {item.kind!=="text" && <div><h3>对客描述</h3><p className="am-body">{item.description}</p></div>}
              <div className="am-tags actions"><span className="badge info">{item.category}</span>
                {item.tags.map(/** 渲染人工标签。参数为标签字符串，返回标签节点，无异常。 */
                  tag=><span className="tag" key={tag}>{tag}</span>)}</div>
              {item.kind==="video" && <Siblings asset={item} editable={edit && !!current} select={select} action={action} busy={busy}/>}
              <dl className="kv"><dt>责任人</dt><dd>{item.owner}</dd><dt>维护人</dt><dd>{item.maintainer}</dd><dt>审核人</dt><dd>{item.reviewer || "—"}</dd>
                {item.review_note && <><dt>审核意见</dt><dd>{item.review_note}</dd></>}
                <dt>更新时间</dt><dd>{dateText(item.updated_at)}</dd>
                <dt>来源</dt><dd>{item.source} · {item.external_id}</dd><dt>素材编号</dt><dd className="mono">{item.id}</dd>
              </dl>
            </div>
            <div className="stack">
              <div><h3>人工检索文本</h3><p className="am-body">{item.retrieval_text}</p></div>
              <div className="inset stack">
                <div className="between"><h3>实际索引</h3><span className="badge neutral">{item.index_stage==="enriched"?"增强版":item.index_stage==="manual"?"人工版":"未记录"}</span></div>
                <small>{item.index_model || "未记录模型"} · {item.index_current===true?"匹配当前模型":item.index_current===false?"需重建":"未核对"}</small>
                {item.index_text && <details><summary>索引文本</summary><p className="am-body">{item.index_text}</p></details>}
                {edit && current && <button value="reindex" onClick={action} disabled={busy || pending || !configured("reindex",capabilities)}><RefreshCw/>重建索引</button>}
              </div>
              <div className="inset stack">
                <div className="between"><h3>检索增强</h3><small>{enhancements[item.enhancement_status]}</small></div>
                {item.enhanced_text && <p className="am-body">{item.enhanced_text}</p>}
                {item.enhancement_mode && <small>{enhancementSources[item.enhancement_mode] ?? item.enhancement_mode}</small>}
                {item.enhancement_error && <p className="error" role="alert">{item.enhancement_error}</p>}
                {edit && current && <>
                  <label className="field">增强方式<select value={method} disabled={busy || pending} onChange={pickMethod}>
                    <option value="default">{methods.default}</option>
                    {item.kind==="image" && <>
                      <option value="ocr" disabled={!configured("ocr",capabilities)}>{methods.ocr}</option>
                      <option value="vision" disabled={!configured("vision",capabilities)}>{methods.vision}</option>
                    </>}
                    {item.kind==="video" && <option value="transcribe" disabled={!configured("transcribe",capabilities)}>{methods.transcribe}</option>}
                  </select></label>
                  {item.enhancement_status==="done" && <label className="check"><input type="checkbox" checked={force} onChange={pickForce} disabled={busy || pending}/>强制重扫</label>}
                  <button value="enhance" onClick={action} disabled={busy || pending || !configured(method,capabilities)}><Sparkles/>{item.enhancement_status==="failed"?"重试增强":force?"重新增强":"增强检索"}</button>
                </>}
              </div>
              <div className="inset stack">
                <div className="between"><h3>对话数据工坊</h3><small>{transfers[item.sync_status]}</small></div>
                {item.sync_error && <p className="error" role="alert">{item.sync_error}</p>}
                {item.status==="approved" && item.sync_status!=="sent" && <button value="sync" onClick={action} disabled={busy || pending}>
                  {item.sync_status==="failed"?<RotateCcw/>:<CloudUpload/>}{item.sync_status==="failed"?"重试回流":"回流至对话工坊"}</button>}
              </div>
            </div>
          </div>
          <VersionLog key={item.id+":"+item.version} asset={item}/>
        </>}
    </div>
  </Dialog>
}

/** 列出可用的同源片段。参数为当前素材、可编辑与忙碌状态、选择及分段事件方法，返回时间码导航，无外抛异常。 */
function Siblings({asset,editable,select,action,busy}:{asset:Asset;editable:boolean;select:(event:MouseEvent<HTMLButtonElement>)=>void;action:(event:MouseEvent<HTMLButtonElement>)=>void;busy:boolean}) {
  const result = useQuery<{items:Asset[]}>("/api/assets/"+encodeURIComponent(asset.id)+"/segments")
  return <section className="am-siblings stack">
    <div className="between"><h3>同源片段 · {result.data?.items.length??"…"}</h3>
      {editable && <button className="small" value="segments" onClick={action} disabled={busy}><Scissors/>编辑分段</button>}</div>
    {!result.data?<Waiting {...result}/>:result.data.items.map(/** 跳转同源片段。参数为素材，返回带绝对时间码的按钮，无异常。 */
      row=><button key={row.id} className="am-sibling" aria-current={row.id===asset.id?"true":undefined} value={row.id} disabled={busy} onClick={select}>
        <span className="timecode">{timecode(row.start_sec)} – {timecode(row.end_sec)}</span><span className="truncate">{row.title}</span><StatusLabel status={row.status}/>
      </button>)}
  </section>
}

type Revision = Omit<Asset,"url"> & {user_id:string;model:string}

/** 仅在展开时读取版本凭据。参数 asset 为当前素材，返回可翻页的快照列表。读取失败可重试。 */
function VersionLog({asset}:{asset:Asset}) {
  const [expanded,setExpanded] = useState(false)
  const [cursors,setCursors] = useState<number[]>([])
  const before = cursors.at(-1)
  const path = "/api/assets/"+encodeURIComponent(asset.id)+"/history?limit=9"+(before?"&before="+before:"")
  const result = useQuery<{items:Revision[]}>(expanded?path:null)
  /** 切换历史区。无参数、返回值及异常。 */
  function toggle() {setExpanded(!expanded)}
  /** 退回已看过的版本页。无参数、返回值及异常。 */
  function previous() {setCursors(cursors.slice(0,-1))}
  /** 以本页末条版本作为排他上界。无参数、返回值及异常。 */
  function next() {
    const version = result.data?.items[7]?.version
    if (version) setCursors([...cursors,version])
  }
  return <section className="am-history">
    <button className="link" aria-expanded={expanded} onClick={toggle}>{expanded?"收起版本历史":"查看版本历史"}</button>
    {expanded && (!result.data ? <Waiting {...result}/> : <div className="stack">
      {result.data.items.slice(0,8).map(/** 对照人工信息和增强信息。参数为历史快照，返回只读详情，无异常。 */
        row=><details key={row.version} className="inset">
          <summary>v{row.version}　<StatusLabel status={row.status}/>　{row.title} · {dateText(row.updated_at)}</summary>
          <dl className="kv">
            <dt>商品编码</dt><dd>{row.product_id}</dd><dt>分类与标签</dt><dd>{[row.category,...row.tags].join(" · ")}</dd>
            <dt>责任与维护</dt><dd>{row.owner} · {row.maintainer}</dd><dt>操作人编号</dt><dd className="mono">{row.user_id}</dd>
            <dt>审核人</dt><dd>{row.reviewer || "—"}</dd><dt>审核意见</dt><dd>{row.review_note || "—"}</dd>
            <dt>对客描述</dt><dd>{row.description}</dd><dt>人工检索</dt><dd>{row.retrieval_text}</dd>
            <dt>增强内容</dt><dd>{row.enhanced_text || "—"}</dd><dt>索引模型</dt><dd>{row.model}</dd>
            {row.kind==="video" && <><dt>原片时间</dt><dd>{timecode(row.start_sec)} – {timecode(row.end_sec)}</dd></>}
          </dl>
        </details>)}
      {!result.data.items.length && <small>该素材暂时没有可查快照。</small>}
      {(before || result.data.items.length>8) && <div className="actions">
        <button disabled={!before} onClick={previous}>较新版本</button>
        <button disabled={result.data.items.length<=8} onClick={next}>更早版本</button>
      </div>}
    </div>)}
  </section>
}
