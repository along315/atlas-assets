-- P08 已发布 PostgreSQL 库增量升级。维护窗口停写、备份并停止旧进程后用 psql -v ON_ERROR_STOP=1 执行。
-- 本次只分离人工问题并重建原先仅存在于内存的拼接文本。保留主键、向量、审核、租约、历史及所有媒体。
BEGIN;
SET LOCAL lock_timeout = '5s';
ALTER TABLE rag_assets ADD COLUMN IF NOT EXISTS manual_question TEXT;
COMMENT ON COLUMN rag_assets.manual_question IS '运营填写的可答问题，旧版迁移前为空';
COMMENT ON COLUMN rag_assets.retrieval_text IS '问题、标题、描述、分类、标签与机器补充组成的实际检索原文';
DO $upgrade$
DECLARE
    material record;
    label_text text;
    assembled text;
BEGIN
    FOR material IN SELECT id, shop_id, retrieval_text, title, description, category, tags, enhanced_text
                    FROM rag_assets WHERE manual_question IS NULL LOOP
        assembled := concat_ws(E'\n', material.retrieval_text, material.title, material.description, material.category);
        FOR label_text IN SELECT json_array_elements_text(material.tags::json) LOOP
            assembled := assembled || E'\n' || label_text;
        END LOOP;
        IF coalesce(material.enhanced_text, '') <> '' THEN
            assembled := assembled || E'\n' || material.enhanced_text;
        END IF;
        UPDATE rag_assets SET manual_question = material.retrieval_text, retrieval_text = assembled
         WHERE id = material.id AND shop_id = material.shop_id AND manual_question IS NULL;
    END LOOP;
END
$upgrade$;
COMMIT;
-- 回退时停写并先备份，执行以下事务后再启动旧版。原机器文本和两组向量仍独立保留。
-- BEGIN;
-- UPDATE rag_assets SET retrieval_text = manual_question WHERE manual_question IS NOT NULL;
-- ALTER TABLE rag_assets DROP COLUMN manual_question;
-- COMMIT;
