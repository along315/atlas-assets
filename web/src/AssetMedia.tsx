import { useRef, useState, type SyntheticEvent } from "react"
import { FileText, Image as Picture, ImageOff, Play, RotateCcw, Video } from "lucide-react"

export const kinds = {text:{title:"文本",icon:FileText}, image:{title:"图片",icon:Picture}, video:{title:"视频",icon:Video}}
export const states = {pending:"待审核",approved:"已发布",rejected:"已驳回",withdrawn:"已撤回",retired:"已失效"}
export const enhancementSources: Record<string,string> = {
  local:"离线特征提取", ocr:"文字识别", vision:"图文识别", transcribe:"语音转写和摘要", cli:"本地模型文字摘要", appkey:"模型 API 文字摘要", connected:"多模态识别",
}
export type Kind = keyof typeof kinds
export type Status = keyof typeof states
export type Media = {id:string; kind:Kind; title:string; url:string; start_sec:number; end_sec:number; product_id:string; source:string; version:number}
export type Asset = Media & {
  external_id:string; status:Status; owner:string; maintainer:string; category:string; tags:string[]; description:string; retrieval_text:string
  index_text:string; index_model:string; index_stage:"manual"|"enriched"; index_current:boolean
  duration_sec:number; generation:number; updated_at:string; review_note:string; reviewer:string; enhanced_text:string; enhancement_mode:string
  enhancement_status:"idle"|"running"|"done"|"failed"; enhancement_error:string; sync_status:"idle"|"pending"|"sent"|"failed"; sync_error:string
}
/** 店内处理配置，布尔字段只代表配置，实际调用结果随资产返回。 */
export interface Capabilities {
  production:boolean
  embedding:{model:string;configured:boolean;dimensions:number;kind:"offline"|"provider"}
  enhancement:string
  ocr:boolean
  vision:boolean
  asr:"vosk"|"provider"|"unconfigured"
  summary:boolean
  issues:string[]
}
export type Hit = Media & {text:string;score:number}
export type Collection = {items:Asset[];total:number;counts:Record<Status|"all",number>;model:string;mode:string;dimensions:number}

/** 格式化绝对时间码。参数 seconds 为非负秒数，返回时分秒字符串并保留有效毫秒，无异常。 */
export function timecode(seconds:number) {
  const ms = Math.round(seconds*1000)
  const hours = Math.floor(ms/3600000)
  const minutes = String(Math.floor(ms/60000)%60).padStart(2,"0")
  const tail = String(Math.floor(ms/1000)%60).padStart(2,"0")
  return (hours ? String(hours).padStart(2,"0")+":" : "") + minutes + ":" + tail + (ms%1000 ? "."+String(ms%1000).padStart(3,"0") : "")
}

/** 绘制状态标签。参数 status 为素材状态，返回带中文的标签，无异常。 */
export function StatusLabel({status}:{status:Status}) {
  const color = {approved:"success",pending:"warning",withdrawn:"neutral",rejected:"danger",retired:"neutral"}
  return <span className={"badge "+color[status]}>{states[status]}</span>
}

/** 为三种模态共用受权预览。参数 item 为列表或投放素材，thumb 表示小图，返回媒体或正文节点。解码失败时支持重试。 */
export function Preview({item,thumb=false}:{item:Asset|Hit;thumb?:boolean}) {
  const [error,setError] = useState(false)
  const video = useRef<HTMLVideoElement>(null)
  /** 标记解码失败。无参数、返回值及异常。 */
  function failed() { setError(true) }
  /** 重新挂载媒体。无参数、返回值及异常。 */
  function retry() { setError(false) }
  /** 兜底恢复时间锚点。参数 event 为加载事件，无返回值，无法跳转时提示重试。 */
  function seek(event:SyntheticEvent<HTMLVideoElement>) {
    const player = event.currentTarget
    try {
      // 有些容器只暴露片段自身的时长，只有保留原始时间轴时才能按绝对秒数定位。
      if (item.start_sec && player.duration>=item.end_sec-0.1 && player.currentTime<item.start_sec) player.currentTime=item.start_sec
    } catch { failed() }
  }
  /** 从本段起点重播。无参数，返回异步空任务，浏览器拒播时交给原生控件处理。 */
  async function replay() {
    const player=video.current
    if (!player) return
    try {
      player.currentTime=player.duration>=item.end_sec-0.1 ? item.start_sec : 0
      await player.play()
    } catch {player.focus()}
  }
  if (item.kind==="text") return <span className={thumb?"thumb am-text":"am-copy"}>
    <FileText size={22}/><span>{"description" in item?item.description:item.text}</span>
  </span>
  // 仅允许本仓的授权媒体和预览路径，避免后端字段异常时浏览器访问站外资源。
  const safe = /^\/api\/(?:assets\/[\w-]+\/preview|media\/[\w-]+)(?:#t=[\d.]+,[\d.]+)?$/.test(item.url)
  // 媒体地址必须同时匹配本条记录的标识和当前视图的权限，防止投放预览退回管理入口。
  const expected = "status" in item ? "/api/assets/"+item.id+"/preview" : "/api/media/"+item.id
  const allowed = safe && item.url.split("#")[0]===expected
  if (error || !allowed) return <span className={thumb?"thumb am-failed":"inset row"}>
    <ImageOff size={19}/>{"status" in item && item.status==="retired" ? "此版本已失效" : "预览不可用"}
    {!thumb && allowed && <button type="button" onClick={retry}>重新加载</button>}
  </span>
  if (thumb) return <span className="thumb">
    {item.kind==="image" ? <img loading="lazy" src={item.url} alt="" onError={failed}/> : <>
      <video muted playsInline tabIndex={-1} aria-hidden="true" preload="metadata" src={item.url} onLoadedMetadata={seek} onError={failed}/>
      <span className="am-play"><Play size={18} fill="currentColor"/></span>
      <span className="duration">{timecode(item.start_sec)} – {timecode(item.end_sec)}</span>
    </>}
  </span>
  return <div className="am-preview">
    <div className="media-viewer">{item.kind==="image" ? <img src={item.url} alt={item.title} onError={failed}/> :
      <video ref={video} controls playsInline aria-label={item.title} preload="metadata" src={item.url} onLoadedMetadata={seek} onError={failed}/>}</div>
    {item.kind==="video" && <div className="between am-range"><span className="timecode">{timecode(item.start_sec)} – {timecode(item.end_sec)}</span>
      <button type="button" className="link" onClick={replay}><RotateCcw/>从 {timecode(item.start_sec)} 播放</button></div>}
  </div>
}
