"""从真实素材目录筛选合成商品，预览已发布片段并验证召回结果。"""

from collections.abc import Callable
import re

from playwright.sync_api import Page, expect


def preview_video(page: Page, shot: Callable[[str], None]) -> None:
    """操作 Page 的目录和授权预览，用 shot(str) 保存目录截图，无返回值。

    未找到已发布片段或预览不可播放时抛 AssertionError，交互超时抛 TimeoutError，
    其余截图回调异常向上传递。
    """
    expect(page.get_by_role("heading", name="全部素材")).to_be_visible()
    expect(page.locator(".asset-card").first).to_be_visible()
    page.get_by_label("商品编码", exact=True).press_sequentially("TRAVEL-01", delay=100)
    page.get_by_role("button", name="筛选", exact=True).click()
    expect(page.locator(".am-meta")).to_contain_text("TRAVEL-01")
    page.wait_for_timeout(1_300)
    shot("overview")
    page.get_by_role("button", name="视频", exact=True).click()
    page.get_by_label("审核状态", exact=True).select_option("approved")
    videos = page.get_by_role("button", name=re.compile(r"^查看视频 .+ 已发布$"))
    expect(videos.first).to_be_visible()
    page.wait_for_timeout(1_000)
    videos.first.click()
    dialog = page.get_by_role("dialog", name="素材详情")
    anchor = dialog.get_by_role("heading", name="人工检索文本", exact=True)
    expect(anchor).to_be_visible()
    reference = anchor.locator("..").locator(".am-body").inner_text().strip()
    assert reference, "已发布视频缺少人工检索文本"
    expect(dialog.locator(".am-sibling").first).to_be_visible()
    # 通过详情页的起播按钮校验真实授权媒体，不直接改写媒体地址或设置播放进度。
    dialog.get_by_role("button", name=re.compile(r"^从 .+ 播放$")).click()
    expect(dialog.locator(".media-viewer video")).to_have_js_property("paused", False)
    page.wait_for_timeout(2_100)
    dialog.get_by_role("button", name="关闭", exact=True).click()


def run(page: Page, shot: Callable[[str], None]) -> None:
    """在 Page 上对同一问题比较人工与增强索引，用 shot(str) 输出素材库和召回结果，无返回值。

    召回结果缺失或投放超量会抛 AssertionError；等待或点击超时抛 TimeoutError，
    其余截图回调异常向上传递。
    """
    preview_video(page, shot)
    question = "远行服务包有几份指南？可以看图和讲解视频吗？"
    page.get_by_role("button", name="召回对比", exact=True).click()
    page.get_by_label("咨询问题").fill(question)
    page.wait_for_timeout(700)
    page.get_by_role("button", name="对比召回").click()
    expect(page.locator(".am-query")).to_have_text(question)
    panels = page.locator(".compare-grid section")
    expect(panels).to_have_count(2)
    for panel in (panels.first, panels.last):
        expect(panel.locator(".am-rank").first).to_be_visible()
    page.wait_for_timeout(1_700)
    shot("result")

    # 对照相同商品和问题的最终投放，允许服务端按阈值过滤低分媒体。
    page.get_by_role("button", name="投放预览", exact=True).click()
    page.get_by_label("咨询问题").fill(question)
    page.get_by_role("button", name="预览投放", exact=True).click()
    expect(page.locator(".am-query")).to_have_text(question)
    expect(page.locator(".am-delivery")).to_be_attached()
    assert page.locator(".am-result.image").count() <= 3, "图片投放超过三张"
    assert page.locator(".am-result.video").count() <= 1, "视频投放超过一条"
    if not page.locator(".am-result.text").count():
        expect(page.locator(".notice.warning")).to_be_visible()
    page.wait_for_timeout(2_000)
