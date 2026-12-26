import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from 'react'
import {
  createStaffBlog,
  deleteNewsArticle,
  generateStaffBlog,
  getStaffBlogSettings,
  listNewsArticles,
  uploadStaffPhoto,
  type NewsArticleBrief,
  type Persona,
  type Store,
} from '../api'
import { explainWorkflowError, shortStoreName } from '../lib/format'
import { formatJaDateTime, NEWS_STATUS } from '../lib/news'
import { checkPhotoFiles, DEFAULT_LIMITS, PHOTO_ACCEPT, type PhotoLimits } from '../lib/staffBlog'
import { PlusIcon, RefreshIcon, UploadIcon } from '../ui/Icons'
import { Banner, Field, Pager, PanelTitle } from '../ui/Layout'

const PAGE_SIZE = 20

/** A message that is already in its final wording (it may hold a file name). */
class Shown extends Error {}

export default function StaffBlogPage({
  token,
  stores,
  personas,
  defaultStoreId,
  onOpenArticle,
}: {
  token: string
  stores: Store[]
  personas: Persona[]
  defaultStoreId: string | null
  onOpenArticle: (id: string) => void
}) {
  const [files, setFiles] = useState<File[]>([])
  const [personaChoice, setPersonaChoice] = useState('')
  const [storeChoice, setStoreChoice] = useState(defaultStoreId || '')
  const [note, setNote] = useState('')
  const [limits, setLimits] = useState<PhotoLimits>(DEFAULT_LIMITS)
  const [step, setStep] = useState('')
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const [over, setOver] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)

  const [articles, setArticles] = useState<NewsArticleBrief[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [statusFilter, setStatusFilter] = useState('')
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState('')

  const busy = !!step
  const personaId = personaChoice || personas[0]?.id || ''
  const storeId = stores.some((s) => s.id === storeChoice) ? storeChoice : ''
  const full = files.length >= limits.maxPhotos

  const previews = useMemo(() => files.map((f) => URL.createObjectURL(f)), [files])
  useEffect(() => () => previews.forEach((u) => URL.revokeObjectURL(u)), [previews])

  const storeName = useMemo(() => {
    const map = new Map(stores.map((s) => [s.id, shortStoreName(s.name)]))
    return (id: string | null) => (id ? map.get(id) || '—' : 'なし')
  }, [stores])
  const personaName = useMemo(() => {
    const map = new Map(personas.map((p) => [p.id, p.name]))
    return (id: string | null) => (id ? map.get(id) || '—' : '標準')
  }, [personas])

  useEffect(() => {
    getStaffBlogSettings(token).then(
      (s) => setLimits({ maxPhotos: s.max_photos, maxPhotoMb: s.max_photo_mb }),
      () => undefined, // the defaults are the server's usual limits
    )
  }, [token])

  const load = useCallback(async () => {
    try {
      const result = await listNewsArticles(token, {
        kind: 'STAFF_BLOG',
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      })
      setArticles(result.items)
      setTotal(result.total)
      setListError('')
    } catch (err) {
      setListError(explainWorkflowError(err, '読み込みに失敗しました'))
    } finally {
      setLoading(false)
    }
  }, [token, page, statusFilter])

  useEffect(() => {
    void load()
  }, [load])

  // Keep refreshing while the AI is writing a draft.
  const writing = articles.some((a) => a.status === 'GENERATING')
  useEffect(() => {
    if (!writing) return
    const timer = window.setInterval(() => void load(), 5000)
    return () => window.clearInterval(timer)
  }, [writing, load])

  function addFiles(list: FileList | null) {
    const picked = Array.from(list || [])
    if (!picked.length) return
    const { accepted, problems } = checkPhotoFiles(picked, files.length, limits, files)
    if (accepted.length) setFiles([...files, ...accepted])
    setMessage(problems.length ? { kind: 'error', text: problems.join(' ') } : null)
  }

  function onDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault()
    setOver(false)
    if (!busy) addFiles(e.dataTransfer.files)
  }

  async function start() {
    if (!files.length || busy) return
    setMessage(null)
    let createdId = ''
    try {
      setStep('下書きを用意しています…')
      const created = await createStaffBlog(token, {
        persona_id: personaId || null,
        store_id: storeId || null,
        note: note.trim(),
      })
      createdId = created.id
      for (let i = 0; i < files.length; i++) {
        setStep(`写真をアップロード中（${i + 1}/${files.length}）…`)
        try {
          await uploadStaffPhoto(token, createdId, files[i])
        } catch (err) {
          throw new Shown(`「${files[i].name}」をアップロードできませんでした：${explainWorkflowError(err)}`)
        }
      }
      setStep('AIに作成を依頼しています…')
      await generateStaffBlog(token, createdId)
      onOpenArticle(createdId)
    } catch (err) {
      // All or nothing: a half-made draft is removed and the form keeps what was entered.
      if (createdId) await deleteNewsArticle(token, createdId).catch(() => undefined)
      setMessage({
        kind: 'error',
        text: err instanceof Shown ? err.message : explainWorkflowError(err, '作成を開始できませんでした'),
      })
      void load()
    } finally {
      setStep('')
    }
  }

  return (
    <div className="cf-page cf-page--wide">
      <div className="cf-panel">
        <PanelTitle
          title="スタッフブログの作成（写真から）"
          sub="スタッフが撮った写真をアップロードすると、AIが写っているものを題材に、選んだAI人格の口調でNEWS用の記事案を作ります。自動では公開されません。内容を確認してから公開してください。"
        />
        <div
          className={`cf-drop${over ? ' is-over' : ''}`}
          onDragOver={(e) => {
            e.preventDefault()
            setOver(true)
          }}
          onDragLeave={() => setOver(false)}
          onDrop={onDrop}
        >
          <div className="cf-drop__title">
            <UploadIcon />
            写真を追加（1〜{limits.maxPhotos}枚）
          </div>
          <p className="cf-drop__note">
            人物・料理・風景など、記事にしたい写真を選んでください。
            <br />
            JPEG / PNG / WebP / GIF・1枚{limits.maxPhotoMb}MBまで。撮影場所などの位置情報は、保存するときに自動で消します。
          </p>
          <button
            type="button"
            className="cf-btn cf-btn--outline"
            onClick={() => inputRef.current?.click()}
            disabled={busy || full}
          >
            {full ? `${limits.maxPhotos}枚選択済み` : '写真を選ぶ'}
          </button>
          <input
            ref={inputRef}
            type="file"
            accept={PHOTO_ACCEPT}
            multiple
            hidden
            onChange={(e) => {
              addFiles(e.target.files)
              e.target.value = ''
            }}
          />
          {files.length > 0 && (
            <div className="cf-thumbs">
              {files.map((file, i) => (
                <div className="cf-thumb" key={`${file.name}-${file.size}-${file.lastModified}`}>
                  <img src={previews[i]} alt={file.name} />
                  <button
                    type="button"
                    className="cf-thumb__del"
                    aria-label={`${file.name} を外す`}
                    disabled={busy}
                    onClick={() => setFiles(files.filter((_, index) => index !== i))}
                  >
                    ×
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="cf-grid-2" style={{ marginTop: 16 }}>
          <Field label="AI人格" hint="この人格の口調で書きます。あとから変えて作り直すこともできます。">
            <select
              className="cf-select"
              value={personaId}
              disabled={busy || personas.length === 0}
              onChange={(e) => setPersonaChoice(e.target.value)}
            >
              {personas.length === 0 && <option value="">標準の文体（AI人格が未登録です）</option>}
              {personas.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="店舗タグ" hint="WordPressの投稿に付ける店舗タグ（あとから変更できます）">
            <select
              className="cf-select"
              value={storeId}
              disabled={busy}
              onChange={(e) => setStoreChoice(e.target.value)}
            >
              <option value="">付けない</option>
              {stores.map((s) => (
                <option key={s.id} value={s.id}>
                  {shortStoreName(s.name)}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field
          label="補足メモ（任意）"
          hint="写真だけでは分からないこと（場所・出来事・人物名など）を書いてください。空欄の場合は、写っている料理や景色そのものの話を書きます。場所や「食べた」などの出来事を、AIは推測で書きません。"
        >
          <textarea
            className="cf-textarea"
            rows={3}
            maxLength={1000}
            value={note}
            disabled={busy}
            placeholder="例：定休日に小樽へ行ってきました。お昼に海鮮丼を食べました。"
            onChange={(e) => setNote(e.target.value)}
          />
        </Field>
        <div className="cf-btnrow" style={{ justifyContent: 'flex-end' }}>
          {step && (
            <span className="cf-news-muted cf-staff-step">
              <span className="cf-spinner cf-spinner--navy cf-news-spin" />
              {step}
            </span>
          )}
          <button
            type="button"
            className="cf-btn cf-btn--navy"
            onClick={start}
            disabled={busy || files.length === 0}
          >
            <PlusIcon />
            {busy ? '作成を開始しています…' : '記事を作成'}
          </button>
        </div>
        {message && (
          <div style={{ marginTop: 14 }}>
            <Banner kind={message.kind}>{message.text}</Banner>
          </div>
        )}
      </div>

      <div className="cf-panel">
        <PanelTitle
          title="スタッフブログの下書き"
          sub={writing ? 'AIが作成中の記事があります。5秒ごとに自動更新しています。' : undefined}
        />
        <div className="cf-staff-listtools">
          <select
            className="cf-select"
            style={{ width: 150 }}
            value={statusFilter}
            aria-label="状態で絞り込む"
            onChange={(e) => {
              setStatusFilter(e.target.value)
              setPage(1)
            }}
          >
            <option value="">すべての状態</option>
            {(['GENERATING', 'DRAFT', 'PUBLISHED'] as const).map((key) => (
              <option key={key} value={key}>
                {NEWS_STATUS[key].label}
              </option>
            ))}
          </select>
          <button type="button" className="cf-btn cf-btn--ghost cf-btn--sm" onClick={() => void load()}>
            <RefreshIcon />
            更新
          </button>
        </div>
        {listError && (
          <div style={{ marginBottom: 12 }}>
            <Banner kind="error">{listError}</Banner>
          </div>
        )}
        {loading ? (
          <div className="cf-empty">読み込み中…</div>
        ) : articles.length === 0 ? (
          <div className="cf-empty">
            {statusFilter
              ? 'この状態の記事はありません。'
              : '下書きはまだありません。上で写真を選んで「記事を作成」を押してください。'}
          </div>
        ) : (
          <div className="cf-news-list">
            {articles.map((a) => {
              const st = NEWS_STATUS[a.status] || { label: a.status, cls: 'gray' }
              const clickable = a.status !== 'FAILED'
              return (
                <button
                  type="button"
                  key={a.id}
                  className="cf-news-item"
                  onClick={() => clickable && onOpenArticle(a.id)}
                  disabled={!clickable}
                >
                  <span className="cf-news-item__thumb">
                    {a.thumb_url ? <img src={a.thumb_url} alt="" /> : <span>写真なし</span>}
                  </span>
                  <span className="cf-news-item__main">
                    <span className="cf-news-item__title">
                      {a.title || (a.status === 'GENERATING' ? '（AIが作成中）' : '（本文はまだありません）')}
                    </span>
                    <span className="cf-news-item__meta">
                      写真：{a.photo_count}枚　AI人格：{personaName(a.persona_id)}　店舗タグ：
                      {storeName(a.store_id)}　更新：{formatJaDateTime(a.updated_at)}
                    </span>
                    {a.error && <span className="cf-news-error">{a.error}</span>}
                  </span>
                  <span className="cf-news-item__badges">
                    <span className={`cf-badge cf-badge--${st.cls}`}>
                      {a.status === 'GENERATING' && <span className="cf-spinner cf-spinner--navy cf-news-spin" />}
                      {st.label}
                    </span>
                  </span>
                </button>
              )
            })}
          </div>
        )}
        <Pager page={page} pageCount={Math.ceil(total / PAGE_SIZE)} onChange={setPage} />
      </div>
    </div>
  )
}
