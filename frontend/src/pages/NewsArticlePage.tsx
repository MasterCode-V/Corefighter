import { useCallback, useEffect, useRef, useState } from 'react'
import {
  deleteNewsArticle,
  getNewsArticle,
  pollJob,
  regenerateNewsArticle,
  researchNewsImages,
  selectNewsImage,
  sendNewsToWordpress,
  updateNewsArticle,
  uploadNewsImage,
  type NewsArticle,
  type NewsSource,
  type Store,
} from '../api'
import { explainWorkflowError, shortStoreName } from '../lib/format'
import { FACT_LABELS, NEWS_STATUS, formatJaDateTime, mapUrl, photoRequestText, stockPhotoUrl } from '../lib/news'
import { ExternalIcon } from '../ui/Icons'
import { Banner, ConfirmDialog, Field, PanelTitle } from '../ui/Layout'
import RichTextEditor from '../ui/RichTextEditor'
import { PhotoPermissionForm } from './NewsPhotoPermissions'

type Draft = { title: string; excerpt: string; body_html: string; store_id: string }

function toDraft(a: NewsArticle): Draft {
  return { title: a.title, excerpt: a.excerpt, body_html: a.body_html, store_id: a.store_id || '' }
}

export default function NewsArticlePage({
  token,
  stores,
  articleId,
  canManage,
  onBack,
  onOpenStaffBlog,
}: {
  token: string
  stores: Store[]
  articleId: string
  canManage: boolean
  onBack: () => void
  /** Called when the id belongs to a staff blog, which has its own editor. */
  onOpenStaffBlog: (id: string) => void
}) {
  const [article, setArticle] = useState<NewsArticle | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState<{ kind: 'ok' | 'error' | 'info'; text: string } | null>(null)
  const [instruction, setInstruction] = useState('')
  const [credit, setCredit] = useState('撮影：パワトレスタッフ')
  const [copiedUrl, setCopiedUrl] = useState('')
  const [permitUrl, setPermitUrl] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [confirmPublish, setConfirmPublish] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)

  // Kept in a ref so a new callback from the parent does not reload the draft.
  const wrongKind = useRef(onOpenStaffBlog)
  useEffect(() => {
    wrongKind.current = onOpenStaffBlog
  })

  const apply = useCallback((a: NewsArticle) => {
    setArticle(a)
    setDraft(toDraft(a))
  }, [])

  useEffect(() => {
    getNewsArticle(token, articleId)
      .then((a) => (a.kind === 'STAFF_BLOG' ? wrongKind.current(a.id) : apply(a)))
      .catch((err) => setMessage({ kind: 'error', text: explainWorkflowError(err, '記事を読み込めませんでした') }))
  }, [token, articleId, apply])

  if (!article || !draft) {
    return (
      <div className="cf-page">
        {message ? <Banner kind="error">{message.text}</Banner> : <div className="cf-empty">読み込み中…</div>}
      </div>
    )
  }

  const dirty =
    draft.title !== article.title ||
    draft.excerpt !== article.excerpt ||
    draft.body_html !== article.body_html ||
    draft.store_id !== (article.store_id || '')
  const locked = article.status === 'GENERATING' || !!busy
  const st = NEWS_STATUS[article.status] || { label: article.status, cls: 'gray' }
  const unconfirmed = new Set(article.facts.unconfirmed || [])
  const photoPages = article.sources.filter((s) => s.verified && (s.photos || 0) > 0)

  /** Nothing is sent: staff paste the text into the owner's contact form. */
  const copyRequest = async (source: NewsSource) => {
    const text = photoRequestText(String(article.facts.name || article.title), source.url)
    try {
      await navigator.clipboard.writeText(text)
      setCopiedUrl(source.url)
    } catch {
      window.prompt('コピーできませんでした。下の文を選んでコピーしてください。', text)
    }
  }
  const overlaps = article.copy_check?.overlaps || []
  const selected = article.selected_image

  async function run(label: string, fn: () => Promise<void>) {
    setBusy(label)
    setMessage(null)
    try {
      await fn()
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err) })
    } finally {
      setBusy('')
    }
  }

  async function persist(): Promise<NewsArticle> {
    if (!dirty || !article || !draft) return article!
    const saved = await updateNewsArticle(token, article.id, {
      title: draft.title,
      excerpt: draft.excerpt,
      body_html: draft.body_html,
      ...(draft.store_id ? { store_id: draft.store_id } : { clear_store: true }),
    })
    apply(saved)
    return saved
  }

  const save = () =>
    run('save', async () => {
      await persist()
      setMessage({ kind: 'ok', text: '保存しました。' })
    })

  const chooseImage = (candidateId: string | null) =>
    run('image', async () => {
      await persist()
      apply(await selectNewsImage(token, article.id, candidateId))
    })

  const researchImages = () =>
    run('imagesearch', async () => {
      const fresh = await researchNewsImages(token, article.id)
      apply(fresh)
      setMessage({ kind: 'ok', text: `画像候補を再検索しました（${fresh.image_candidates.length}件）。` })
    })

  const upload = (file: File) =>
    run('upload', async () => {
      await persist()
      apply(await uploadNewsImage(token, article.id, file, credit))
      setMessage({ kind: 'ok', text: '画像をアップロードしました。' })
    })

  const regenerate = () =>
    run('regenerate', async () => {
      const { job_id } = await regenerateNewsArticle(token, article.id, instruction)
      setArticle({ ...article, status: 'GENERATING' })
      const job = await pollJob(token, job_id, undefined, 600_000)
      const fresh = await getNewsArticle(token, article.id)
      apply(fresh)
      if (job.status !== 'COMPLETED' || fresh.error) {
        throw new Error(fresh.error || job.error || '再生成に失敗しました')
      }
      setInstruction('')
      setMessage({ kind: 'ok', text: '本文を再生成しました。内容を確認してください。' })
    })

  const sendWordpress = (publish: boolean) =>
    run(publish ? 'publish' : 'wpdraft', async () => {
      await persist()
      const { job_id } = await sendNewsToWordpress(token, article.id, publish)
      const job = await pollJob(token, job_id, undefined, 300_000)
      const fresh = await getNewsArticle(token, article.id)
      apply(fresh)
      if (job.status !== 'COMPLETED') throw new Error(job.error || 'WordPressへの送信に失敗しました')
      setMessage({
        kind: 'ok',
        text: publish || fresh.status === 'PUBLISHED'
          ? 'WordPressのNEWSに公開しました。'
          : 'WordPressに下書きとして保存しました。',
      })
    })

  const remove = () =>
    run('delete', async () => {
      await deleteNewsArticle(token, article.id)
      onBack()
    })

  return (
    <div className="cf-page cf-page--wide">
      <div className="cf-news-head">
        <span className={`cf-badge cf-badge--${st.cls}`}>{st.label}</span>
        {article.image_status === 'UNDECIDED' && <span className="cf-badge cf-badge--amber">画像未確定</span>}
        {article.wordpress_post_id && (
          <span className="cf-news-muted">WordPress投稿ID：{article.wordpress_post_id}</span>
        )}
        {article.published_url && (
          <a href={article.published_url} target="_blank" rel="noreferrer" className="cf-news-link">
            公開ページを開く <ExternalIcon />
          </a>
        )}
        <span className="cf-news-muted" style={{ marginLeft: 'auto' }}>
          更新：{formatJaDateTime(article.updated_at)}
        </span>
      </div>

      {message && (
        <div style={{ marginBottom: 14 }}>
          <Banner kind={message.kind}>{message.text}</Banner>
        </div>
      )}
      {article.error && !message && (
        <div style={{ marginBottom: 14 }}>
          <Banner kind="error">{article.error}</Banner>
        </div>
      )}
      {article.status === 'GENERATING' && (
        <div style={{ marginBottom: 14 }}>
          <Banner kind="info">本文を作成中です。完了すると自動で表示されます。</Banner>
        </div>
      )}

      <div className="cf-news-grid">
        <div>
          <div className="cf-panel">
            <PanelTitle title="記事の編集" />
            <Field label="タイトル" required>
              <input
                className="cf-input"
                value={draft.title}
                maxLength={200}
                disabled={locked}
                onChange={(e) => setDraft({ ...draft, title: e.target.value })}
              />
            </Field>
            <div className="cf-grid-2">
              <Field label="店舗タグ">
                <select
                  className="cf-select"
                  value={draft.store_id}
                  disabled={locked}
                  onChange={(e) => setDraft({ ...draft, store_id: e.target.value })}
                >
                  <option value="">付けない</option>
                  {stores.map((s) => (
                    <option key={s.id} value={s.id}>
                      {shortStoreName(s.name)}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="抜粋（検索結果向けの要約）">
                <input
                  className="cf-input"
                  value={draft.excerpt}
                  maxLength={300}
                  disabled={locked}
                  onChange={(e) => setDraft({ ...draft, excerpt: e.target.value })}
                />
              </Field>
            </div>
            <span className="cf-field__label">本文</span>
            <p className="cf-news-muted" style={{ margin: '2px 0 8px' }}>
              冒頭のあいさつ（日付入り）と電話・LINEの案内は公開時に自動で付きます。
            </p>
            <RichTextEditor
              value={draft.body_html}
              disabled={locked}
              onChange={(html) => setDraft((d) => (d ? { ...d, body_html: html } : d))}
            />
            <div className="cf-btnrow" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
              {dirty && <span className="cf-news-muted">未保存の変更があります</span>}
              <button type="button" className="cf-btn cf-btn--navy" onClick={save} disabled={locked || !dirty}>
                {busy === 'save' ? '保存中…' : '保存'}
              </button>
            </div>
          </div>

          {overlaps.length > 0 && (
            <div className="cf-panel">
              <PanelTitle title="参照元と似ている文" sub="参照元ページの文章とほぼ同じ文があります。言い換えるか削除してください。" />
              <ul className="cf-news-overlaps">
                {overlaps.map((s) => (
                  <li key={s}>{s}</li>
                ))}
              </ul>
            </div>
          )}

          <div className="cf-panel">
            <PanelTitle
              title="画像"
              sub="本文の参照元ページにある物件の写真（本文とセット）、工事のYouTube動画、ライセンスを確認できる周辺の写真、一般的なイメージ写真の順に候補を出し、いちばん合うものを自動で選びます。リアルエコノミーの画像は候補に含みません。別の候補に変える・外す・スタッフ撮影の写真をアップロードすることもできます。"
            />
            {selected && article.image_status === 'SELECTED' ? (
              <div className="cf-news-selected">
                <img src={article.thumb_url || ''} alt="" referrerPolicy="no-referrer" />
                <div>
                  <div className="cf-news-selected__title">選択中：{selected.title || 'スタッフ撮影'}</div>
                  {selected.kind === 'upload' ? (
                    <div className="cf-news-muted">クレジット：{selected.credit || '（なし）'}</div>
                  ) : (
                    <div className="cf-news-muted">
                      {selected.creator} ／ {selected.license} ／ {selected.provider}
                    </div>
                  )}
                  {selected.auto && <div className="cf-news-muted">自動で選ばれた画像です。内容を確認してください。</div>}
                  {selected.caption && <div className="cf-news-muted">記事での表示：※{selected.caption}</div>}
                  <button
                    type="button"
                    className="cf-btn cf-btn--ghost cf-btn--sm"
                    style={{ marginTop: 8 }}
                    onClick={() => chooseImage(null)}
                    disabled={locked}
                  >
                    {selected.kind === 'video' ? '動画' : '画像'}を外す（画像未確定に戻す）
                  </button>
                </div>
              </div>
            ) : (
              <Banner kind="info">画像未確定：画像なしの状態です。</Banner>
            )}

            <div className="cf-news-images-head">
              <span className="cf-subcard__title">画像候補（{article.image_candidates.length}件）</span>
              <button
                type="button"
                className="cf-btn cf-btn--ghost cf-btn--sm"
                onClick={researchImages}
                disabled={locked}
              >
                {busy === 'imagesearch' ? '検索中…' : '画像候補を再検索'}
              </button>
            </div>
            {(article.facts.image_search_errors || []).length > 0 && (
              <p className="cf-news-error">
                {article.facts.image_search_errors!.join(' ／ ')}（「画像候補を再検索」で再度探せます）
              </p>
            )}
            {article.image_candidates.length === 0 ? (
              <p className="cf-news-muted">利用条件を確認できる画像は見つかりませんでした。</p>
            ) : (
              <div className="cf-news-images">
                {article.image_candidates.map((c) => {
                  const isVideo = c.kind === 'video'
                  const isSelected = selected?.kind !== 'upload' && selected?.id === c.id
                  return (
                    <div key={c.id} className={`cf-news-image${isSelected ? ' is-selected' : ''}`}>
                      <img src={c.thumb_url} alt={c.title} loading="lazy" referrerPolicy="no-referrer" />
                      <div className="cf-news-image__body">
                        {(isVideo || c.permitted || c.source_photo || c.general) && (
                          <div>
                            <span className={`cf-badge cf-badge--${c.permitted || c.source_photo ? 'green' : 'navyline'}`}>
                              {isVideo ? '動画' : c.permitted ? '許可済み' : c.source_photo ? '参照元の写真' : 'イメージ'}
                            </span>
                            {c.no_reuse && <span className="cf-badge cf-badge--amber">無断転載禁止の記載あり</span>}
                          </div>
                        )}
                        <div className="cf-news-image__title">{c.title}</div>
                        <div className="cf-news-muted">
                          {c.relation}
                          {c.query && <>：{c.query}</>}
                        </div>
                        <div className="cf-news-muted">
                          {isVideo || c.permitted ? '提供' : c.source_photo ? '出典' : '撮影'}：{c.creator}
                          {c.published && <> ／ 公開日 {c.published}（検索結果）</>}
                        </div>
                        <div className="cf-news-muted">
                          {c.license_url ? (
                            <a href={c.license_url} target="_blank" rel="noreferrer">
                              {c.license}
                            </a>
                          ) : (
                            c.license
                          )}
                          {' ／ '}
                          {c.page_url ? (
                            <a href={c.page_url} target="_blank" rel="noreferrer">
                              {c.provider}
                            </a>
                          ) : (
                            c.provider
                          )}
                        </div>
                        <button
                          type="button"
                          className={`cf-btn cf-btn--sm ${isSelected ? 'cf-btn--ghost' : 'cf-btn--outline'}`}
                          onClick={() => chooseImage(c.id)}
                          disabled={locked || isSelected}
                        >
                          {isSelected ? '選択中' : isVideo ? 'この動画を載せる' : 'この画像を使う'}
                        </button>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}

            <div className="cf-subcard__title" style={{ marginTop: 16 }}>
              スタッフ撮影の写真をアップロード
            </div>
            <p className="cf-news-muted" style={{ margin: '2px 0 8px' }}>
              スマートフォンでこの画面を開くと、現場でそのまま撮影して追加できます。
              <a
                className="cf-news-link"
                href={mapUrl(String(article.facts.name || ''), String(article.facts.address || ''))}
                target="_blank"
                rel="noreferrer"
              >
                現場の地図を開く <ExternalIcon />
              </a>
              {' ／ '}
              <a
                className="cf-news-link"
                href={stockPhotoUrl(String(article.facts.address || ''))}
                target="_blank"
                rel="noreferrer"
              >
                有料写真（PIXTA）を探す <ExternalIcon />
              </a>
            </p>
            <div className="cf-grid-2" style={{ alignItems: 'end' }}>
              <Field label="写真の下に表示するクレジット">
                <input
                  className="cf-input"
                  value={credit}
                  maxLength={200}
                  disabled={locked}
                  onChange={(e) => setCredit(e.target.value)}
                />
              </Field>
              <div style={{ paddingBottom: 12 }}>
                <input
                  ref={fileRef}
                  type="file"
                  accept="image/*"
                  hidden
                  onChange={(e) => {
                    const file = e.target.files?.[0]
                    e.target.value = ''
                    if (file) void upload(file)
                  }}
                />
                <button
                  type="button"
                  className="cf-btn cf-btn--outline"
                  onClick={() => fileRef.current?.click()}
                  disabled={locked}
                >
                  {busy === 'upload' ? 'アップロード中…' : '写真を選ぶ'}
                </button>
              </div>
            </div>
          </div>
        </div>

        <div>
          <div className="cf-panel">
            <PanelTitle title="WordPress" />
            <p className="cf-news-muted" style={{ marginTop: 0 }}>
              カテゴリ「NEWS」に送信します。公開すると buyersbox.co.jp に掲載されます。
            </p>
            <div className="cf-news-actions">
              <button
                type="button"
                className="cf-btn cf-btn--outline cf-btn--block"
                onClick={() => sendWordpress(false)}
                disabled={locked}
              >
                {busy === 'wpdraft'
                  ? '送信中…'
                  : article.status === 'PUBLISHED'
                    ? '公開中の記事を更新'
                    : 'WordPressに下書き保存'}
              </button>
              {article.status !== 'PUBLISHED' && (
                <button
                  type="button"
                  className="cf-btn cf-btn--navy cf-btn--block"
                  onClick={() => setConfirmPublish(true)}
                  disabled={locked}
                >
                  {busy === 'publish' ? '公開中…' : 'NEWSに公開'}
                </button>
              )}
            </div>
          </div>

          <div className="cf-panel">
            <PanelTitle title="本文を再生成" sub="確認済みの事実をもとに本文を書き直します（参照元は再確認、新しい検索はしません）。" />
            <Field label="追加の指示（任意）">
              <input
                className="cf-input"
                value={instruction}
                maxLength={300}
                placeholder="例：もう少し短く／工事の進捗を詳しく"
                disabled={locked || article.status === 'PUBLISHED'}
                onChange={(e) => setInstruction(e.target.value)}
              />
            </Field>
            <button
              type="button"
              className="cf-btn cf-btn--outline cf-btn--block"
              onClick={regenerate}
              disabled={locked || article.status === 'PUBLISHED'}
            >
              {busy === 'regenerate' ? '再生成中…（1〜2分）' : '本文を再生成'}
            </button>
            {dirty && <p className="cf-news-muted">※再生成すると未保存の編集は失われます。</p>}
          </div>

          <div className="cf-panel">
            <PanelTitle title="物件情報" sub="公開情報で確認した内容です。本文に使えるのはこの情報だけです。" />
            <table className="cf-news-facts">
              <tbody>
                {FACT_LABELS.filter(([key]) => article.facts[key]).map(([key, label]) => (
                  <tr key={key}>
                    <th>{label}</th>
                    <td>
                      {String(article.facts[key])}
                      {unconfirmed.has(key) && (
                        <span className="cf-badge cf-badge--amber" style={{ marginLeft: 6 }}>
                          未確認
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {unconfirmed.size > 0 && (
              <p className="cf-news-muted">「未確認」の数値は参照元ページで確認できなかったため、本文には使っていません。</p>
            )}
          </div>

          <div className="cf-panel">
            <PanelTitle title="参照元" sub={`確認日：${article.checked_on || '—'}`} />
            {article.facts.finished_note && (
              <p className="cf-news-error">
                完成済みの可能性があります：{article.facts.finished_note}。公開しないでください。
              </p>
            )}
            {article.facts.single_source && (
              <p className="cf-news-error">
                物件を確認できた参照元が1サイトのみです。公開前に別の情報源（事業者・自治体の公開情報など）でも確認してください。
              </p>
            )}
            {article.facts.start_unconfirmed && (
              <p className="cf-news-error">
                確認できたのは工期の予定だけで、工事が始まっていることは参照元で確認できていません。公開前に確認してください。
              </p>
            )}
            {article.facts.completion_unknown && (
              <p className="cf-news-error">
                竣工時期を確認できていません。すでに完成している可能性があるため、公開前に現在の状況を確認してください。
              </p>
            )}
            {article.facts.start_proof?.text && (
              <p className="cf-news-muted">
                工事中の確認：「{article.facts.start_proof.text}」（
                <a href={article.facts.start_proof.url} target="_blank" rel="noreferrer">
                  {article.facts.start_proof.publisher || '参照元'}
                </a>
                ）
              </p>
            )}
            <ul className="cf-news-sources">
              {article.sources.map((s) => (
                <li key={s.url}>
                  <span className={`cf-badge cf-badge--${s.verified ? 'green' : 'outline-gray'}`}>
                    {s.verified ? '確認済み' : '未確認'}
                  </span>
                  <a href={s.url} target="_blank" rel="noreferrer">
                    {s.title || s.url}
                  </a>
                  <div className="cf-news-muted">
                    {s.publisher} ／ 確認日 {s.checked_at}
                    {s.matched_on && <> ／ {s.matched_on}で一致</>}
                    {s.note && <> ／ {s.note}</>}
                  </div>
                </li>
              ))}
            </ul>
          </div>

          {photoPages.length > 0 && (
            <div className="cf-panel">
              <PanelTitle
                title="物件の写真がある参照元ページ"
                sub="これらのページの写真は、画像候補に「参照元の写真」として出ます（出典としてページ名を表示）。サイトから使用許可をもらって登録すると、表示が「写真提供：○○」に変わります。"
              />
              <ul className="cf-news-sources">
                {photoPages.map((s) => (
                  <li key={s.url}>
                    <span className={`cf-badge cf-badge--${s.no_reuse ? 'amber' : 'navyline'}`}>
                      {s.no_reuse ? '無断転載禁止の記載あり' : '写真あり'}
                    </span>
                    <a href={s.url} target="_blank" rel="noreferrer">
                      {s.title || s.url}
                    </a>
                    <div className="cf-news-muted">
                      {s.publisher} ／ 画像 約{s.photos}枚
                      {s.no_reuse && <> ／ 無断転載を禁止する記載があります</>}
                    </div>
                    <button
                      type="button"
                      className="cf-btn cf-btn--outline cf-btn--sm"
                      style={{ marginTop: 6 }}
                      onClick={() => void copyRequest(s)}
                    >
                      {copiedUrl === s.url ? 'コピーしました' : '許可のお願い文をコピー'}
                    </button>
                    {canManage && (
                      <button
                        type="button"
                        className="cf-btn cf-btn--ghost cf-btn--sm"
                        style={{ marginTop: 6, marginLeft: 6 }}
                        onClick={() => setPermitUrl(permitUrl === s.url ? '' : s.url)}
                        disabled={locked}
                      >
                        許可をもらった
                      </button>
                    )}
                    {permitUrl === s.url && (
                      <PhotoPermissionForm
                        token={token}
                        site={s.url}
                        siteName={s.publisher}
                        onSaved={() => {
                          setPermitUrl('')
                          return researchImages()
                        }}
                      />
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div className="cf-panel">
            <PanelTitle title="削除" />
            <p className="cf-news-muted" style={{ marginTop: 0 }}>
              下書きを削除しても、物件は紹介済みとして履歴に残ります（もう一度記事にするときは「物件ストック・履歴」でストックに戻してください）。
            </p>
            <button
              type="button"
              className="cf-btn cf-btn--danger cf-btn--block"
              onClick={() => setConfirmDelete(true)}
              disabled={locked}
            >
              この記事を削除
            </button>
          </div>
        </div>
      </div>

      <div className="cf-panel">
        <PanelTitle title="プレビュー" sub="公開時のイメージです（日付は公開日に置き換わります）。" />
        <div className="cf-preview cf-news-preview" dangerouslySetInnerHTML={{ __html: article.preview_html }} />
      </div>

      {confirmPublish && (
        <ConfirmDialog
          title="NEWSに公開しますか？"
          message={
            article.image_status === 'UNDECIDED'
              ? '画像未確定のまま公開します（本文に画像は入りません）。内容を確認済みであれば公開してください。'
              : 'buyersbox.co.jp のNEWSに公開します。内容を確認済みであれば公開してください。'
          }
          confirmLabel="公開する"
          busy={busy === 'publish'}
          onCancel={() => setConfirmPublish(false)}
          onConfirm={() => {
            setConfirmPublish(false)
            void sendWordpress(true)
          }}
        />
      )}
      {confirmDelete && (
        <ConfirmDialog
          title="記事を削除しますか？"
          message="この下書きを削除します。元に戻せません。"
          busy={busy === 'delete'}
          onCancel={() => setConfirmDelete(false)}
          onConfirm={() => {
            setConfirmDelete(false)
            void remove()
          }}
        />
      )}
    </div>
  )
}
