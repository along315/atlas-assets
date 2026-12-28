import { useEffect, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react"
import { DatabaseZap, Boxes, ChevronRight, ClipboardCheck, GalleryHorizontalEnd, Layers3, LayoutGrid, List, LogOut, Menu, MonitorPlay, Plus, RefreshCw, Search, SlidersHorizontal, Sparkles, Store } from "lucide-react"
import { logout, type User } from "./api"
import { dateText, Pages, params, useMenu, useQuery, Waiting } from "./AssetUI"
import { enhancementSources, kinds, Preview, states, StatusLabel, type Capabilities, type Collection, type Kind, type Status } from "./AssetMedia"
import AssetInspector from "./AssetInspector"
import Retrieval from "./Retrieval"
import AssetProcessing from "./AssetProcessing"
import "./atlas.css"
import "./product.css"

const menus = [
  {icon:GalleryHorizontalEnd, name:"全部素材"},
  {icon:ClipboardCheck, name:"审核队列"},
  {icon:Sparkles, name:"召回对比"},
  {icon:MonitorPlay, name:"投放预览"},
  {icon:DatabaseZap, name:"加工与索引"},
]
const roles:Record<string,string> = {admin:"管理员",operator:"运营人员",reviewer:"审核员",service:"服务账号",agent:"坐席",visitor:"访客"}
type LibraryProps = {productContext:string; remember:(product:string)=>void;queue:boolean;edit:boolean;epoch:number;open:(id:string)=>void;selected:string}
const limit = 12

/** 提供独立的素材运营入口。参数 user 为已验证身份，返回导航、权限对应的工作区和详情窗，无外抛异常。 */
export default function Product({user}:{user:User}) {
  const edit = ["admin","operator"].includes(user.role)
  const review = ["admin","reviewer"].includes(user.role)
  const manage = edit || review
  const [page,setPage] = useState(manage?0:3)
  const [selected,setSelected] = useState("")
  const [epoch,setEpoch] = useState(0)
  const [productContext,remember] = useState("")
  const capabilities = useQuery<Capabilities>(manage ? "/api/assets-capabilities" : null)
  const [invalidated,setInvalidated] = useState(0)
  const menu = useMenu()
  const channel = "atlas-assets-"+user.shop_id
  /** 同店另一个窗口修改、撤回或重切时通知当前页，无参数，返回可选清理函数。浏览器不支持时保留手动刷新。 */
  function watchLibrary() {
    if (typeof BroadcastChannel==="undefined") return
    let listener:BroadcastChannel
    // 浏览器隐私策略可能禁止创建通道，此时保留手动刷新和服务端版本检查。
    try { listener = new BroadcastChannel(channel) } catch { return }
    /** 收到无内容更新信号，失效结果只会停留在本店，不在标签间传素材。无参数、返回值或异常。 */
    function invalidate() {
      /** 递增数字序号，返回新数字，无异常。 */
      function advance(value:number) { return value+1 }
      setInvalidated(advance)
    }
    listener.onmessage = invalidate
    /** 移除当前店铺的监听，无参数、返回值或异常。 */
    function release() { listener.close() }
    return release
  }
  useEffect(watchLibrary,[channel])
  /** 打开业务页面。参数 event 为导航点击事件，无返回值及异常。 */
  function navigate(event:MouseEvent<HTMLButtonElement>) {
    menu.close()
    setPage(Number(event.currentTarget.value))
    window.scrollTo(0,0)
  }
  /** 关闭详情并移除媒体节点。无参数、返回值及异常。 */
  function close() {setSelected("")}
  /** 写入后按编号回读，保持搜索条件。参数 id 为素材标识字符串，无返回值及异常。 */
  function changed(id:string,mutated = false) {
    setSelected(id)
    setEpoch(epoch+1)
    // 仅在真实写入后通知其他页面；只读预览不会让其他人的操作失效。
    if (mutated && typeof BroadcastChannel!=="undefined") {
      try {
        const sender = new BroadcastChannel(channel)
        sender.postMessage("changed")
        sender.close()
      } catch { /* 跨页通知不可用不影响已完成的写操作和本页回读。 */ }
    }
  }
  return <div className={menu.open?"app nav-open":"app"} data-product="assets">
    <aside className="sidebar" id="nav">
      <div className="brand"><span className="brand-mark"><Layers3/></span>Atlas</div>
      <div className="product"><Boxes/><strong>多模态素材库</strong></div>
      <nav className="nav" aria-label="工作空间">
        {menus.map(/** 显示当前身份可用的入口。参数为菜单定义及数字下标，返回按钮组或空值，无异常。 */
          ({icon:Icon,name},index)=>!manage && index!==3 ? null :
            <div key={name}>{index===0 && <div className="nav-label">素材管理</div>}{(index===2 || (!manage && index===3)) && <div className="nav-label">检索与投放</div>}
              <button value={index} className="nav-item" aria-current={index===page?"page":undefined} onClick={navigate}><Icon/>{name}</button></div>)}
      </nav>
      <div className="sidebar-footer">
        <span className="avatar">{user.name.slice(0,1)}</span>
        <div>{user.name}<small>{roles[user.role]??user.role}</small></div>
        <button className="icon-btn" title="退出登录" aria-label="退出登录" onClick={logout}><LogOut/></button>
      </div>
    </aside>
    {menu.open && <button className="backdrop" aria-label="收起导航" onClick={menu.close}/>}
    <div className="workspace" inert={menu.open}>
      <header className="topbar">
        <button className="icon-btn menu-toggle" aria-label="菜单" aria-controls="nav" ref={menu.button} aria-expanded={menu.open} onClick={menu.toggle}><Menu/></button>
        <div className="breadcrumb"><span>多模态素材库</span><ChevronRight/><strong>{menus[page].name}</strong></div>
        <div className="top-actions"><Store size={16}/>{user.shop_id}</div>
      </header>
      <main className="content">
        {manage && page!==4 && capabilities.error && <Waiting {...capabilities}/>}
        {manage && page!==4 && capabilities.data?.production && !capabilities.data.embedding.configured &&
          <div className="notice warning" role="status">生产向量服务未配置。可在加工与索引中核对配置，已发布素材仍可撤回。</div>}
        {page<2 ? <Library key={page} productContext={productContext} remember={remember} queue={page===1} edit={edit} epoch={epoch+invalidated} open={setSelected} selected={selected}/> :
          page===4 && manage ? <AssetProcessing edit={edit} capabilities={capabilities} epoch={epoch+invalidated} product={productContext} open={setSelected} changed={changed} /> :
          <Retrieval key={page} product={productContext} remember={remember} compare={page===2} epoch={epoch} invalidated={invalidated} open={manage?setSelected:undefined}/>}
      </main>
      {selected && <AssetInspector capabilities={capabilities.data} id={selected} user={user} edit={edit} review={review} close={close} changed={changed} epoch={epoch}/>}
    </div>
  </div>
}

/** 管理网格、紧凑列表和待审队列。参数为队列模式、权限、刷新序号、打开详情函数和选中标识，返回素材浏览页，读取失败可重试。 */
function Library({queue,edit,epoch,open,selected,productContext,remember}:LibraryProps) {
  const [kind,setKind] = useState("")
  const [status,setStatus] = useState(queue?"pending":"")
  const [offset,setOffset] = useState(0)
  const [list,setList] = useState(queue)
  const [term,setTerm] = useState("")
  const [product,setProduct] = useState(productContext)
  const [filters,setFilters] = useState({q:"",product_id:productContext})
  const result = useQuery<Collection>("/api/assets?"+params({...filters,status,kind,limit,offset}),epoch)
  const data = result.data
  /** 审核或重切使末页归零时退至实际末页，无参数、返回值或异常。 */
  function clampPage() {
    if (data && !data.items.length && offset>=data.total && offset) {
      setOffset(Math.max(0,Math.floor((data.total-1)/limit)*limit))
    }
  }
  useEffect(clampPage,[data,offset])
  /** 选择模态。参数 event 为点击事件，无返回值及异常。 */
  function switchKind(event:MouseEvent<HTMLButtonElement>) {setKind(event.currentTarget.value);setOffset(0)}
  /** 选择审核状态。参数 event 为选择框事件，无返回值及异常。 */
  function switchStatus(event:ChangeEvent<HTMLSelectElement>) {setStatus(event.target.value);setOffset(0)}
  /** 记录待查询输入。参数 event 为文本框事件，无返回值及异常。 */
  function input(event:ChangeEvent<HTMLInputElement>) {
    if (event.target.name==="q") setTerm(event.target.value)
    else setProduct(event.target.value)
  }
  /** 将关键词与商品编码一起交给服务端。参数 event 为表单事件，无返回值及异常。 */
  function search(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setOffset(0)
    setFilters({q:term.trim(),product_id:product.trim()})
    remember(product.trim())
    result.retry()
  }
  /** 重置筛选，同时保留待审页的固定状态。无参数、返回值及异常。 */
  function reset() {
    setKind("");setStatus(queue?"pending":"");setTerm("");setProduct("")
    setFilters({q:"",product_id:""});setOffset(0);remember("")
  }
  /** 切换展示密度。参数 event 为视图按钮事件，无返回值及异常。 */
  function view(event:MouseEvent<HTMLButtonElement>) {setList(event.currentTarget.value==="list")}
  /** 打开选中条目或新建表单。参数 event 为带编号的按钮事件，无返回值及异常。 */
  function select(event:MouseEvent<HTMLButtonElement>) {open(event.currentTarget.value)}
  return <>
    <div className="page-head">
      <div><h1>{queue?"审核队列":"全部素材"} <small className="am-total">{queue?data?.counts.pending:data?.counts.all}</small></h1>
        <p>{queue?"逐条核对素材、适用商品和人工检索内容。":"管理商品图文、讲解视频和可独立召回的片段。"}</p>
      </div>
      <div className="actions">
        <button aria-label="刷新素材" title="刷新素材" onClick={result.retry}><RefreshCw/>刷新</button>
        {edit && !queue && <button className="primary" value="new" onClick={select}><Plus/>添加素材</button>}
      </div>
    </div>
    <section className="panel am-filters">
      <div className="between">
        <div className="tabs" aria-label="素材类型">
          <button className={!kind?"active":""} aria-pressed={!kind} value="" onClick={switchKind}>全部类型</button>
          {(Object.keys(kinds) as Kind[]).map(/** 生成各模态切换项。参数为类型键，返回按钮，无异常。 */
            key=>{const {title,icon:Icon}=kinds[key];return <button key={key} value={key} aria-pressed={kind===key} className={kind===key?"active":""} onClick={switchKind}><Icon/>{title}</button>})}
        </div>
        <div className="segmented"><button className={list?"":"active"} aria-label="网格视图" aria-pressed={!list} value="grid" onClick={view}><LayoutGrid/></button>
          <button className={list?"active":""} aria-label="列表视图" aria-pressed={list} value="list" onClick={view}><List/></button></div>
      </div>
      <form className="toolbar" onSubmit={search}>
        <div className="search"><Search/><input type="search" aria-label="搜索素材" maxLength={200} placeholder="搜索素材" name="q" value={term} onChange={input}/></div>
        <input className="am-product" aria-label="商品编码" name="product_id" maxLength={80} value={product} onChange={input} placeholder="商品编码"/>
        {!queue && <select aria-label="审核状态" value={status} onChange={switchStatus}>
          <option value="">全部状态</option>
          {(Object.keys(states) as Status[]).map(/** 显示状态及全店计数。参数为状态键，返回选项，无异常。 */
            key=><option value={key} key={key}>{states[key]}{data?" · "+data.counts[key]:""}</option>)}
        </select>}
        <button><SlidersHorizontal/>筛选</button>
        {(term || product || filters.q || filters.product_id || kind || (!queue && status)) && <button className="link" type="button" onClick={reset}>清空</button>}
      </form>
    </section>
    {!data ? <Waiting {...result}/> : <>
      <div className="between am-meta"><span>找到 <strong>{data.total}</strong> 项{filters.q && " · “"+filters.q+"”"}{filters.product_id && " · "+filters.product_id}</span>
        <small>{enhancementSources[data.mode] ?? data.mode}　{data.model} · {data.dimensions} 维</small>
      </div>
      <div className={"asset-grid"+(list?" am-list":"")}>
        {data.items.map(/** 每一项都使用受权数据与真实预览。参数为素材记录，返回可聚焦的卡片，无异常。 */
          item=>{
            const {title,icon:Icon} = kinds[item.kind]
            return <button className={"asset-card"+(selected===item.id?" selected":"")} key={item.id+":"+item.version} value={item.id} onClick={select} aria-label={"查看"+title+" "+item.title+" "+states[item.status]}>
              <Preview item={item} thumb/>
              <span className="asset-body">
                <span className="between"><span className="am-kind"><Icon size={15}/>{title} · {item.category}</span><StatusLabel status={item.status}/></span>
                <strong className="am-title">{item.title}</strong>
                {list && <span className="truncate muted">{item.description}</span>}
                <span className="between am-owner"><span>{item.product_id} · v{item.version}</span><span>{item.maintainer}</span></span>
                {list && <small>{dateText(item.updated_at)} · {item.source}</small>}
              </span>
            </button>
          })}
      </div>
      {data.items.length===0 && <div className="panel empty"><GalleryHorizontalEnd/>{queue?"当前条件下没有待审核素材":"没有匹配的素材"}</div>}
      <Pages total={data.total} offset={offset} limit={limit} move={setOffset}/>
    </>}
  </>
}
