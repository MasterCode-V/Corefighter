import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  deleteNewsArticle,
  deleteStaffPhoto,
  generateStaffBlog,
  getNewsArticle,
  getStaffBlogSettings,
  pollJob,
  sendNewsToWordpress,
  updateNewsArticle,
  uploadStaffPhoto,
  type NewsArticle,
  type NewsPhoto,
  type Persona,
  type StaffBlogSettings,
  type Store,
} from '../api'
import { explainWorkflowError, shortStoreName } from '../lib/format'
import { NEWS_STATUS, formatJaDateTime } from '../lib/news'
import {
  DEFAULT_LIMITS,
  PHOTO_ACCEPT,
  addPhotoToBody,
  bodyIsEmpty,
  checkPhotoFiles,
  movePhotoInBody,
  normalizeHtml,
  openWarnings,
  photoPlaces,
  removePhotoFromBody,
  tidyStaffBody,
} from '../lib/staffBlog'
import { ExternalIcon } from '../ui/Icons'
import { Banner, ConfirmDialog, Field, PanelTitle, Toggle } from '../ui/Layout'
import RichTextEditor from '../ui/RichTextEditor'

/** Everything staff can change on this screen and save. */
type Draft = {
  title: string
  excerpt: string
  body_html: string
  store_id: string
  closing_line: string
  staff_note: string
  persona_id: string
  dial_footer: boolean
  featured_photo: boolean
}

function toDraft(a: NewsArticle): Draft {
  return {
    title: a.title,
    excerpt: a.excerpt,
    body_html: normalizeHtml(a.body_html),
    store_id: a.store_id || '',
    closing_line: a.closing_line,
    staff_note: a.staff_note,
    persona_id: a.persona_id || '',
    dial_footer: a.dial_footer,
    featured_photo: a.featured_photo,
  }
}

/** A message that is already in its final wording (it may hold a file name). */
class Shown extends Error {}

type Message = { kind: 'ok' | 'error' | 'info'; text: string }

export default function StaffBlogArticlePage({
  token,
  stores,
  personas,
  articleId,
  onBack,
  onOpenBuilding,
}: {
  token: string
  stores: Store[]
  personas: Persona[]
  articleId: string
  onBack: () => void
  /** Called when the id belongs to a building article, which has its own editor. */
  onOpenBuilding: (id: string) => void
}) {
  const [article, setArticle] = useState<NewsArticle | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [busy, setBusy] = useState('')
  const [progress, setProgress] = useState('')
  const [message, setMessage] = useState<Message | null>(null)
  const [instruction, setInstruction] = useState('')
  const [settings, setSettings] = useState<StaffBlogSettings | null>(null)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [confirmPublish, setConfirmPublish] = useState(false)
  const [confirmRewrite, setConfirmRewrite] = useState(false)
  const [confirmPhoto, setConfirmPhoto] = useState<NewsPhoto | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  // Kept in a ref so a new callback from the parent does not reload the draft.
  const wrongKind = useRef(onOpenBuilding)
  useEffect(() => {
    wrongKind.current = onOpenBuilding
  })

  const apply = useCallback((a: NewsArticle) => {
    setArticle(a)
    setDraft(toDraft(a))
  }, [])

  useEffect(() => {
    getNewsArticle(token, articleId)
      .then((a) => (a.kind === 'STAFF_BLOG' ? apply(a) : wrongKind.current(a.id)))
      .catch((err) => setMessage({ kind: 'error', text: explainWorkflowError(err, '記事を読み込めませんでした') }))
  }, [token, articleId, apply])

  useEffect(() => {
    getStaffBlogSettings(token).then(setSettings, () => undefined)
  }, [token])

  // While the AI is writing, look every few seconds until the draft is back.
  const writing = article?.status === 'GENERATING'
  useEffect(() => {
    if (!writing) return
    let stopped = false
    const timer = window.setInterval(async () => {
      try {
        const fresh = await getNewsArticle(token, articleId)
        if (stopped || fresh.status === 'GENERATING') return
        apply(fresh)
        setMessage(fresh.error ? null : { kind: 'ok', text: '記事案ができました。内容を確認してください。' })
      } catch {
        /* a failed look is tried again at the next tick */
      }
    }, 3000)
    return () => {
      stopped = true
      window.clearInterval(timer)
    }
  }, [writing, token, articleId, apply])

  const photos = article?.photos
  const tidy = useCallback((root: HTMLElement) => tidyStaffBody(root, photos || []), [photos])
  const saved = useMemo(() => (article ? toDraft(article) : null), [article])
  const layout = useMemo(
    () => photoPlaces(draft?.body_html || '', photos || []),
    [draft?.body_html, photos],
  )
  const warnings = useMemo(
    () => openWarnings(article?.facts.warnings, draft?.title || '', draft?.body_html || '', draft?.excerpt || ''),
    [article?.facts.warnings, draft?.title, draft?.body_html, draft?.excerpt],
  )

  if (!article || !draft || !saved) {
    return (
      <div className="cf-page">
        {message ? <Banner kind="error">{message.text}</Banner> : <div className="cf-empty">読み込み中…</div>}
      </div>
    )
  }

  const dirty = (Object.keys(saved) as Array<keyof Draft>).some((key) => draft[key] !== saved[key])
  const locked = writing || !!busy
  const published = article.status === 'PUBLISHED'
  const hasBody = !bodyIsEmpty(draft.body_html)
  const st = NEWS_STATUS[article.status] || { label: article.status, cls: 'gray' }
  const limits = settings
    ? { maxPhotos: settings.max_photos, maxPhotoMb: settings.max_photo_mb }
    : DEFAULT_LIMITS
  const hints = article.facts.hints || []
  // A persona this account cannot pick (or none) is shown as its own first choice.
  const personaKnown = personas.some((p) => p.id === draft.persona_id)
  const closingDefault = settings?.closing_default || ''

  const edit = (changes: Partial<Draft>) => setDraft((d) => (d ? { ...d, ...changes } : d))

  async function run(label: string, fn: () => Promise<void>) {
    setBusy(label)
    setMessage(null)
    try {
      await fn()
    } catch (err) {
      setMessage({ kind: 'error', text: err instanceof Shown ? err.message : explainWorkflowError(err) })
    } finally {
      setBusy('')
      setProgress('')
    }
  }

  async function persist(): Promise<NewsArticle> {
    if (!dirty || !article || !draft) return article!
    const result = await updateNewsArticle(token, article.id, {
      title: draft.title,
      excerpt: draft.excerpt,
      body_html: draft.body_html,
      closing_line: draft.closing_line,
      staff_note: draft.staff_note,
      dial_footer: draft.dial_footer,
      featured_photo: draft.featured_photo,
      ...(personaKnown ? { persona_id: draft.persona_id } : {}),
      ...(draft.store_id ? { store_id: draft.store_id } : { clear_store: true }),
    })
    apply(result)
    return result
  }

  const save = () =>
    run('save', async () => {
      await persist()
      setMessage({ kind: 'ok', text: '保存しました。' })
    })

  const generate = () =>
    run('generate', async () => {
      // A rewrite replaces title, body, excerpt and closing sentence. The store
      // tag and the two switches stay, so they are saved first.
      const kept = await updateNewsArticle(token, article.id, {
        dial_footer: draft.dial_footer,
        featured_photo: draft.featured_photo,
        ...(draft.store_id ? { store_id: draft.store_id } : { clear_store: true }),
      })
      setArticle(kept)
      await generateStaffBlog(token, article.id, {
        instruction: instruction.trim(),
        persona_id: personaKnown ? draft.persona_id : null,
        note: draft.staff_note,
      })
      setInstruction('')
      setArticle({ ...kept, status: 'GENERATING', error: null })
    })

  const addPhotos = (picked: File[]) => {
    const { accepted, problems } = checkPhotoFiles(picked, article.photos.length, limits)
    if (!accepted.length) {
      setMessage(problems.length ? { kind: 'error', text: problems.join(' ') } : null)
      return
    }
    void run('upload', async () => {
      const failed = [...problems]
      for (const [index, file] of accepted.entries()) {
        setProgress(`${index + 1}/${accepted.length}`)
        try {
          // Only the photo list changes: what is being edited stays as it is.
          setArticle(await uploadStaffPhoto(token, article.id, file))
        } catch (err) {
          failed.push(`「${file.name}」をアップロードできませんでした：${explainWorkflowError(err)}`)
          // The photo may have arrived all the same: show what the server has.
          const fresh = await getNewsArticle(token, article.id).catch(() => null)
          if (fresh) setArticle(fresh)
          break
        }
      }
      if (failed.length) throw new Shown(failed.join(' '))
      setMessage({
        kind: 'ok',
        text: '写真を追加しました。「本文に入れる」で記事に入ります。写真の内容から書き直すときは「記事を再作成」を押してください。',
      })
    })
  }

  const removePhoto = (photo: NewsPhoto) =>
    run('photo', async () => {
      await persist() // the server takes the photo out of the saved body
      apply(await deleteStaffPhoto(token, article.id, photo.id))
      setMessage({ kind: 'ok', text: '写真を削除しました。' })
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
        text:
          publish || fresh.status === 'PUBLISHED'
            ? 'WordPressのNEWSに公開しました。'
            : 'WordPressに下書きとして保存しました。',
      })
    })

  const remove = () =>
    run('delete', async () => {
      await deleteNewsArticle(token, article.id)
      onBack()
    })

  const publishMessage = [
    'buyersbox.co.jp のNEWSに公開します。',
    draft.closing_line.trim()
      ? `締めの一文は「${draft.closing_line.trim()}」です。休業日や営業時間が違う日は、書き換えてから公開してください。`
      : '締めの一文は入っていません。',
    warnings.length > 0 ? `確認が必要な表現が${warnings.length}件残っています。` : '',
    layout.places.size === 0 ? '本文に写真が入っていません。' : '',
  ]
    .filter(Boolean)
    .join('\n')

  return (
    <div className="cf-page cf-page--wide">
      <div className="cf-news-head">
        <span className={`cf-badge cf-badge--${st.cls}`}>
          {writing && <span className="cf-spinner cf-spinner--navy cf-news-spin" />}
          {st.label}
        </span>
        <span className="cf-badge cf-badge--outline-gray">スタッフブログ</span>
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
      {writing && (
        <div style={{ marginBottom: 14 }}>
          <Banner kind="info">
            AIが写真を見て記事を書いています（1〜2分ほど）。完了すると自動で表示されます。この画面を閉じても作成は続きます。
          </Banner>
        </div>
      )}
      {!writing && !hasBody && (
        <div style={{ marginBottom: 14 }}>
          <Banner kind="info">
            まだ本文がありません。写真を確認して、右の「AIで記事を作成」から作成してください。
          </Banner>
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
                onChange={(e) => edit({ title: e.target.value })}
              />
            </Field>
            <div className="cf-grid-2">
              <Field label="店舗タグ">
                <select
                  className="cf-select"
                  value={draft.store_id}
                  disabled={locked}
                  onChange={(e) => edit({ store_id: e.target.value })}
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
                  onChange={(e) => edit({ excerpt: e.target.value })}
                />
              </Field>
            </div>
            <span className="cf-field__label">本文</span>
            <p className="cf-news-muted" style={{ margin: '2px 0 8px' }}>
              写真は本文の中に入っています。写真を入れる・外す・位置を変える操作は、下の「写真」で行えます。
              本文に入れられる画像は「写真」に追加したものだけです。
            </p>
            <div className="cf-staff-body">
              <RichTextEditor
                value={draft.body_html}
                disabled={locked}
                tidy={tidy}
                onChange={(html) => edit({ body_html: html })}
              />
            </div>
            <div style={{ marginTop: 14 }}>
              <Field
                label="締めの一文"
                hint="記事の最後に入ります。休業日や営業時間が違う日は、公開前にここを書き換えてください。空にすると締めの一文なしになります。"
              >
                <textarea
                  className="cf-textarea"
                  rows={2}
                  maxLength={300}
                  value={draft.closing_line}
                  disabled={locked}
                  onChange={(e) => edit({ closing_line: e.target.value })}
                />
              </Field>
              {closingDefault && draft.closing_line.trim() !== closingDefault && (
                <button
                  type="button"
                  className="cf-btn cf-btn--ghost cf-btn--sm cf-staff-reset"
                  disabled={locked}
                  onClick={() => edit({ closing_line: closingDefault })}
                >
                  標準の文にする：「{closingDefault}」
                </button>
              )}
            </div>
            <div className="cf-staff-switches">
              <div className="cf-staff-switch">
                <span>
                  本文の最初の写真をアイキャッチ画像にする
                  <span className="cf-news-muted">オフにすると、共通の「3店舗」の画像を使います。</span>
                </span>
                <Toggle
                  checked={draft.featured_photo}
                  onChange={(next) => !locked && edit({ featured_photo: next })}
                />
              </div>
              <div className="cf-staff-switch">
                <span>
                  電話・LINEの案内を記事の最後に付ける
                  <span className="cf-news-muted">締めの一文の下に、買取の案内を入れます。</span>
                </span>
                <Toggle
                  checked={draft.dial_footer}
                  onChange={(next) => !locked && edit({ dial_footer: next })}
                />
              </div>
            </div>
            <div className="cf-btnrow" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
              {dirty && <span className="cf-news-muted">未保存の変更があります</span>}
              <button type="button" className="cf-btn cf-btn--navy" onClick={save} disabled={locked || !dirty}>
                {busy === 'save' ? '保存中…' : '保存'}
              </button>
            </div>
          </div>

          {warnings.length > 0 && (
            <div className="cf-panel">
              <PanelTitle
                title="確認が必要な表現"
                sub="写真にも補足メモにもない内容や、写真そのものについての話が、記事に残っている可能性があります。問題なければそのままで構いません。違う場合はタイトル・本文・抜粋を直してください（直すとこの一覧から消えます）。"
              />
              <ul className="cf-news-overlaps">
                {warnings.map((w) => (
                  <li key={w.phrase}>
                    「{w.phrase}」
                    {w.reason && <span className="cf-news-muted">　{w.reason}</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div className="cf-panel">
            <PanelTitle
              title={`写真（${article.photos.length} / ${limits.maxPhotos}枚）`}
              sub="AIはこの写真を見て記事を書きます。撮影場所などの位置情報は保存時に消してあります。"
              action={
                <>
                  <input
                    ref={fileRef}
                    type="file"
                    accept={PHOTO_ACCEPT}
                    multiple
                    hidden
                    onChange={(e) => {
                      const picked = Array.from(e.target.files || [])
                      e.target.value = ''
                      if (picked.length) addPhotos(picked)
                    }}
                  />
                  <button
                    type="button"
                    className="cf-btn cf-btn--outline cf-btn--sm"
                    onClick={() => fileRef.current?.click()}
                    disabled={locked || article.photos.length >= limits.maxPhotos}
                  >
                    {busy === 'upload' ? `アップロード中…${progress}` : '写真を追加'}
                  </button>
                </>
              }
            />
            {article.photos.length === 0 ? (
              <Banner kind="info">写真がありません。「写真を追加」から1枚以上入れてください。</Banner>
            ) : (
              <div className="cf-news-images">
                {article.photos.map((photo, index) => {
                  const place = layout.places.get(photo.id)
                  return (
                    <div key={photo.id} className="cf-news-image">
                      <a href={photo.url} target="_blank" rel="noreferrer" title="大きく表示">
                        <img src={photo.thumb_url} alt={photo.description || `写真${index + 1}`} loading="lazy" />
                      </a>
                      <div className="cf-news-image__body">
                        <div>
                          <span className={`cf-badge cf-badge--${place ? 'green' : 'outline-gray'}`}>
                            {place ? `本文に掲載中（上から${place}番目）` : '本文に入っていません'}
                          </span>
                        </div>
                        <div className="cf-news-image__title">写真{index + 1}</div>
                        <div className="cf-news-muted">
                          {photo.description
                            ? `AIが見た内容：${photo.description}`
                            : 'まだAIは見ていません（作成・再作成のときに見ます）'}
                        </div>
                        {place ? (
                          <div className="cf-staff-photoactions">
                            <button
                              type="button"
                              className="cf-btn cf-btn--ghost cf-btn--sm"
                              title="本文の中で1つ上へ移動"
                              disabled={locked || place <= 1}
                              onClick={() => edit({ body_html: movePhotoInBody(draft.body_html, photo, -1) })}
                            >
                              ↑ 上へ
                            </button>
                            <button
                              type="button"
                              className="cf-btn cf-btn--ghost cf-btn--sm"
                              title="本文の中で1つ下へ移動"
                              disabled={locked || place >= layout.blocks}
                              onClick={() => edit({ body_html: movePhotoInBody(draft.body_html, photo, 1) })}
                            >
                              ↓ 下へ
                            </button>
                            <button
                              type="button"
                              className="cf-btn cf-btn--ghost cf-btn--sm"
                              disabled={locked}
                              onClick={() => edit({ body_html: removePhotoFromBody(draft.body_html, photo) })}
                            >
                              本文から外す
                            </button>
                          </div>
                        ) : (
                          <button
                            type="button"
                            className="cf-btn cf-btn--outline cf-btn--sm"
                            disabled={locked}
                            onClick={() => edit({ body_html: addPhotoToBody(draft.body_html, photo) })}
                          >
                            本文に入れる（最後に追加）
                          </button>
                        )}
                        <button
                          type="button"
                          className="cf-btn cf-btn--ghost cf-btn--sm cf-staff-photodel"
                          disabled={locked}
                          onClick={() => setConfirmPhoto(photo)}
                        >
                          この写真を削除
                        </button>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>

        <div>
          <div className="cf-panel">
            <PanelTitle title="WordPress" />
            <p className="cf-news-muted" style={{ marginTop: 0 }}>
              カテゴリ「NEWS」に送信します。公開すると buyersbox.co.jp に掲載されます。自動では公開されません。
            </p>
            <div className="cf-news-actions">
              <button
                type="button"
                className="cf-btn cf-btn--outline cf-btn--block"
                onClick={() => sendWordpress(false)}
                disabled={locked || !hasBody}
              >
                {busy === 'wpdraft' ? '送信中…' : published ? '公開中の記事を更新' : 'WordPressに下書き保存'}
              </button>
              {!published && (
                <button
                  type="button"
                  className="cf-btn cf-btn--navy cf-btn--block"
                  onClick={() => setConfirmPublish(true)}
                  disabled={locked || !hasBody}
                >
                  {busy === 'publish' ? '公開中…' : 'NEWSに公開'}
                </button>
              )}
            </div>
            {!hasBody && <p className="cf-news-muted">本文を作成すると送信できます。</p>}
          </div>

          <div className="cf-panel">
            <PanelTitle
              title={hasBody ? 'AIで記事を再作成' : 'AIで記事を作成'}
              sub="AIが写真を見て、写っている料理・人・景色そのものの話を書きます。写真にも補足メモにもない場所・人名・出来事は、推測で書きません。"
            />
            <Field label="AI人格" hint="この人格の口調で書きます。">
              <select
                className="cf-select"
                value={personaKnown ? draft.persona_id : ''}
                disabled={locked || published || personas.length === 0}
                onChange={(e) => edit({ persona_id: e.target.value })}
              >
                {!personaKnown && (
                  <option value="">{article.persona_id ? '現在のAI人格のまま' : '標準の文体'}</option>
                )}
                {personas.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field
              label="補足メモ（任意）"
              hint="写真だけでは分からないこと（場所・出来事・人物名など）を書いてください。空欄でも作成できます。"
            >
              <textarea
                className="cf-textarea"
                rows={3}
                maxLength={1000}
                value={draft.staff_note}
                disabled={locked || published}
                onChange={(e) => edit({ staff_note: e.target.value })}
              />
            </Field>
            {hints.length > 0 && (
              <div className="cf-staff-hints">
                <div className="cf-news-muted">
                  写真だけでは分からなかったこと（補足メモに書くと記事に入れられます）
                </div>
                <ul>
                  {hints.map((hint) => (
                    <li key={hint}>{hint}</li>
                  ))}
                </ul>
              </div>
            )}
            <Field label="書き方の希望（任意）">
              <input
                className="cf-input"
                value={instruction}
                maxLength={500}
                placeholder="例：もう少し短く／料理の話を中心に"
                disabled={locked || published}
                onChange={(e) => setInstruction(e.target.value)}
              />
            </Field>
            <button
              type="button"
              className="cf-btn cf-btn--outline cf-btn--block"
              onClick={() => (hasBody ? setConfirmRewrite(true) : void generate())}
              disabled={locked || published || article.photos.length === 0}
            >
              {busy === 'generate' ? '依頼中…' : hasBody ? '記事を再作成' : '記事を作成'}
            </button>
            {published ? (
              <p className="cf-news-muted">
                公開済みの記事は再作成できません。本文を直接編集して「公開中の記事を更新」を押してください。
              </p>
            ) : article.photos.length === 0 ? (
              <p className="cf-news-muted">写真を1枚以上追加すると作成できます。</p>
            ) : (
              <p className="cf-news-muted">1〜2分ほどかかります。</p>
            )}
          </div>

          <div className="cf-panel">
            <PanelTitle title="削除" />
            <p className="cf-news-muted" style={{ marginTop: 0 }}>
              この下書きと、アップロードした写真を削除します。WordPressに送った投稿は消えません。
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
        <PanelTitle
          title="プレビュー"
          sub={
            dirty
              ? '保存済みの内容の、公開時のイメージです。未保存の変更は、保存するとここに反映されます。'
              : '公開時のイメージです。'
          }
        />
        {article.preview_html.trim() ? (
          <div className="cf-preview cf-news-preview" dangerouslySetInnerHTML={{ __html: article.preview_html }} />
        ) : (
          <div className="cf-empty">本文を作成すると、ここに表示されます。</div>
        )}
      </div>

      {confirmRewrite && (
        <ConfirmDialog
          title="記事を作り直しますか？"
          message="タイトル・本文・抜粋・締めの一文を、AIが書き直します。いまの文章は残りません。"
          confirmLabel="作り直す"
          onCancel={() => setConfirmRewrite(false)}
          onConfirm={() => {
            setConfirmRewrite(false)
            void generate()
          }}
        />
      )}
      {confirmPhoto && (
        <ConfirmDialog
          title="写真を削除しますか？"
          message="この写真を削除します。本文からも外れます。文章はそのまま残るので、必要なら本文を直すか、記事を再作成してください。"
          onCancel={() => setConfirmPhoto(null)}
          onConfirm={() => {
            const photo = confirmPhoto
            setConfirmPhoto(null)
            void removePhoto(photo)
          }}
        />
      )}
      {confirmPublish && (
        <ConfirmDialog
          title="NEWSに公開しますか？"
          message={publishMessage}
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
          message="この下書きと写真を削除します。元に戻せません。"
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
