import { useState, useEffect, type FormEvent, type MouseEvent } from "react"
import { ArrowUpRight, GalleryHorizontalEnd, ScanSearch, Search, Sparkles } from "lucide-react"
import { params, useQuery, Waiting } from "./AssetUI"
import { kinds, Preview, timecode, type Hit } from "./AssetMedia"

type Result = {thresholds?:Partial<Record<Hit["kind"],number>>;limits?:Partial<Record<Hit["kind"],number>>;items:Hit[]; fallback:string; model:string; dimensions:number; metric:string; mode:string; backend:string}
type Pair = {before:Result;after:Result}
type Inspect = {open?:(id:string)=>void}
type RetrievalProps = Inspect & {compare:boolean;epoch:number;invalidated:number;product:string;remember:(product:string)=>void}

/** 按需调用排序对比、检索或投放接口。参数为是否对比、刷新序号和可选详情入口，返回查询页，失败可重新查询。 */
export default function Retrieval({compare,epoch,open,product,remember,invalidated}:RetrievalProps) {
  const [candidates,setCandidates] = useState(false)
  const [query,setQuery] = useState("")
  const [expired,setExpired] = useState(false)
  const [submittedAt,setSubmittedAt] = useState(invalidated+epoch)
  const stale = expired || submittedAt!==invalidated+epoch
  /** 后台标签恢复时让原有投放结果失效，不自动重放可能计费的向量查询。无参数，返回回收方法，无异常。 */
  function observe() {
    /** 当前文档切到后台时卸载媒体，无参数、返回值或异常。 */
    function hide() { if (document.hidden && query) setExpired(true) }
    document.addEventListener("visibilitychange",hide)
    /** 释放文档监听，无参数、返回值或异常。 */
    function clear() { document.removeEventListener("visibilitychange",hide) }
    return clear
  }
  useEffect(observe,[query])
  const [run,setRun] = useState(0)
  const apiName = compare?"search/compare":candidates?"search":"delivery"
  const result = useQuery<Result|Pair>(query && !stale?"/api/"+apiName+"?"+query:null,run)
  const data = result.data
  const meta = data && ("before" in data?data.after:data)
  /** 仅在用户提交后执行新问题，区分表单草稿和已运行查询。参数 event 为提交事件，无返回值及异常。 */
  function search(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = Object.fromEntries(new FormData(event.currentTarget)) as Record<string,string>
    if (!fields.product_id.trim() || !fields.q.trim()) return
    remember(fields.product_id.trim())
    setSubmittedAt(invalidated+epoch)
    setExpired(false)
    setQuery(params({...fields,q:fields.q.trim(),product_id:fields.product_id.trim()}))
    setRun(run+1)
  }
  /** 切换服务端最终投放和候选查询。参数 event 为按钮事件，无返回值及异常。 */
  function switchView(event:MouseEvent<HTMLButtonElement>) {setCandidates(event.currentTarget.value==="all")}
  /** 定位运营版本。参数 event 为素材按钮事件，无返回值及异常。 */
  function inspect(event:MouseEvent<HTMLButtonElement>) {open?.(event.currentTarget.value)}
  return <>
    <div className="page-head">
      <div><h1>{compare?"召回对比":"投放预览"}</h1><p>{compare?"对照同一问题在人工文本与增强索引中的排名和余弦相似度。":"仅检索当前商品的已发布素材，按服务端投放结果预览。"}</p></div>
      {!compare && <div className="segmented"><button value="delivery" className={candidates?"":"active"} aria-pressed={!candidates} onClick={switchView}>实际投放</button>
        <button value="all" className={candidates?"active":""} aria-pressed={candidates} onClick={switchView}>候选素材</button></div>}
    </div>
    <form className="panel toolbar am-lab" onSubmit={search}>
      <label className="field">商品编码<input name="product_id" required maxLength={80} defaultValue={product} pattern=".*\S.*" placeholder="输入商品编码"/></label>
      <label className="field am-question">咨询问题<input name="q" type="search" required maxLength={500} pattern=".*\S.*" placeholder="输入需要核对的咨询内容"/></label>
      <label className="field">返回上限<input name="limit" type="number" min={1} max={100} defaultValue={10} required/></label>
      <button className="primary"><Search/>{compare?"对比召回":candidates?"检索候选":"预览投放"}</button>
    </form>
    {!compare && meta?.thresholds && <div className="actions">{Object.entries(meta.thresholds).map(
      /** 将接口返回的模态和数值阈值转为说明元素，缺少上限时留空，无异常。 */
      ([key,value])=>{
        const kind=key as Hit["kind"]
        const limit=meta.limits?.[kind]
        return kinds[kind] && <span className="tag" key={key}>{kinds[kind].title} ≥ {value}{limit ? " · 最多 "+limit : ""}</span>
      })}</div>}
    {!query ? <div className="empty panel"><ScanSearch/>输入问题后查看{compare?"两组排名":"真实检索结果"}</div> : stale ? <div role="status" className="notice warning">素材可能已变化，请重新查询。</div> : !data || !meta ? <Waiting {...result}/> : <>
      <div className="between"><h2 className="am-query">{new URLSearchParams(query).get("q")}</h2>
        <small>{new URLSearchParams(query).get("product_id")} · {meta.mode==="local"?"离线特征":meta.mode==="connected"?"向量服务":meta.mode} · {meta.model} · {meta.dimensions} 维 · {meta.metric} · {meta.backend}</small>
      </div>
      {"before" in data ? <div className="compare-grid">
        <Ranking result={data.before} open={open}/><Ranking result={data.after} baseline={data.before} open={open}/>
      </div> : <>
        {!candidates && data.fallback && <div className="notice warning" role="status">{data.fallback}</div>}
        {candidates ? <Ranking result={data} open={open} candidates/> : <div className="am-delivery">
          {data.items.map(/** 按真实返回顺序展示投放结果。参数为单条命中，返回预览卡，无异常。 */
            item=><article className={"panel stack am-result "+item.kind} key={item.id}>
              <div className="between"><h3>{item.title}</h3><span className="badge success">{kinds[item.kind].title} · {item.score.toFixed(4)}</span></div>
              <Preview item={item}/>
              {item.kind!=="text" && <p className="am-body">{item.text}</p>}
              <div className="between"><small>{item.source} · v{item.version} · {item.id}</small>
                {open && <button className="link" value={item.id} onClick={inspect}>查看素材<ArrowUpRight/></button>}</div>
            </article>)}
          {!data.items.length && !data.fallback && <div className="panel empty">没有可投放素材</div>}
        </div>}
      </>}
    </>}
  </>
}

/** 对比同一标识的名次和分数，缺失时不虚构零分。参数为召回结果、可选基线、候选模式与查看函数，返回排名列表，无异常。 */
function Ranking({result,baseline,open,candidates}:{result:Result;baseline?:Result;candidates?:boolean}&Inspect) {
  /** 跳转到选中素材。参数 event 为点击事件，无返回值及异常。 */
  function inspect(event:MouseEvent<HTMLButtonElement>) {open?.(event.currentTarget.value)}
  return <section className="panel stack">
    <div className="panel-head"><h2>{baseline?<Sparkles/>:<GalleryHorizontalEnd/>}{candidates?"全部候选":baseline?"增强索引":"人工文本"} · {result.items.length}</h2></div>
    {result.items.map(/** 展示名次变化。参数为命中项与数字下标，返回带分数和时间码的行，无异常。 */
      (item,index)=>{
        const position = baseline?.items.findIndex(/** 查找同一素材。参数为基线命中项，返回是否相同的布尔值，无异常。 */
          hit=>hit.id===item.id && hit.version===item.version)??-1
        const delta = position>=0 ? item.score-baseline!.items[position].score : undefined
        const cutoff = result.thresholds?.[item.kind]
        const pass = cutoff!==undefined && item.score>=cutoff
        return <div className="am-rank" key={item.id}>
          <b className="am-order">{String(index+1).padStart(2,"0")}</b>
          <div className="am-rank-main">
            <div className="between"><strong>{item.title}</strong><b className="mono" title={String(item.score)}>{item.score.toFixed(4)}</b></div>
            <div className="progress"><i style={{width:100*Math.max(0,Math.min(1,item.score))+"%"}}/></div>
            <div className="between"><small>{kinds[item.kind].title} · {item.source} · v{item.version} {item.kind==="video" && timecode(item.start_sec)+" – "+timecode(item.end_sec)}</small>
              {baseline && <span className={"badge "+(delta===undefined?"info":delta===0?"neutral":delta>0?"success":"warning")}>
                {delta===undefined?"新进入结果":"原第 "+(position+1)+" 名 · "+(delta>0?"+":"")+delta.toFixed(4)}</span>}
              {candidates && cutoff!==undefined && <span className={"badge "+(pass?"success":"neutral")}>{pass?"达到阈值":"低于阈值"}</span>}
            </div>
            <details><summary>查看内容</summary><Preview item={item}/><small>{item.id}</small></details>
            {open && <button className="link" value={item.id} onClick={inspect}>素材详情<ArrowUpRight/></button>}
          </div>
        </div>
      })}
    {!result.items.length && <p className="empty">没有命中已发布素材</p>}
  </section>
}
