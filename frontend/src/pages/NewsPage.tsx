import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  createNewsRun,
  getNewsRun,
  getNewsStock,
  listNewsArticles,
  listNewsRuns,
  type NewsArticleBrief,
  type NewsRun,
  type NewsRunDetail,
  type NewsStockSummary,
  type Store,
} from '../api'
import { explainWorkflowError, shortStoreName } from '../lib/format'
import { formatJaDateTime, NEWS_STATUS, RUN_STATUS, isRunActive } from '../lib/news'
import { PlusIcon, RefreshIcon } from '../ui/Icons'
import { Banner, Field, Pager, PanelTitle } from '../ui/Layout'

const PAGE_SIZE = 20
const MAX_COUNT = 10

export default function NewsPage({
  token,
  stores,
  defaultStoreId,
  onOpenArticle,
  onOpenHistory,
}: {
  token: string
  stores: Store[]
  defaultStoreId: string | null
  onOpenArticle: (id: string) => void
  onOpenHistory: () => void
}) {
  const [count, setCount] = useState(3)
  const [storeId, setStoreId] = useState(defaultStoreId || '')
  const [note, setNote] = useState('')
  const [starting, setStarting] = useState(false)
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)

  const [runs, setRuns] = useState<NewsRun[]>([])
  const [openRun, setOpenRun] = useState<NewsRunDetail | null>(null)
  const [articles, setArticles] = useState<NewsArticleBrief[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [statusFilter, setStatusFilter] = useState('')
  const [loading, setLoading] = useState(true)
  const [stock, setStock] = useState<NewsStockSummary | null>(null)

  const storeName = useMemo(() => {
    const map = new Map(stores.map((s) => [s.id, shortStoreName(s.name)]))
    return (id: string | null) => (id ? map.get(id) || '—' : 'なし')
  }, [stores])

  const load = useCallback(async () => {
    try {
      // The stock count is only a hint: the page works without it.
      void getNewsStock(token).then(setStock, () => undefined)
      const [r, a] = await Promise.all([
        listNewsRuns(token, 10),
        listNewsArticles(token, {
          kind: 'CONSTRUCTION',
          status: statusFilter || undefined,
          limit: PAGE_SIZE,
          offset: (page - 1) * PAGE_SIZE,
        }),
      ])
      setRuns(r)
      setArticles(a.items)
      setTotal(a.total)
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err, '読み込みに失敗しました') })
    } finally {
      setLoading(false)
    }
  }, [token, page, statusFilter])

  useEffect(() => {
    void load()
  }, [load])

  // Keep refreshing while a run is researching / writing.
  const active = runs.some((r) => isRunActive(r.status))
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => {
      void load()
      if (openRun) void getNewsRun(token, openRun.id).then(setOpenRun).catch(() => undefined)
    }, 5000)
    return () => window.clearInterval(timer)
  }, [active, load, openRun, token])

  async function start() {
    setStarting(true)
    setMessage(null)
    try {
      await createNewsRun(token, { count, store_id: storeId || null, note: note.trim() || undefined })
      setMessage({
        kind: 'ok',
        text: `${count}件の作成を開始しました。バックグラウンドで処理するため、画面を閉じても続行されます（目安：数分〜十数分）。`,
      })
      setNote('')
      await load()
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err, '開始できませんでした') })
    } finally {
      setStarting(false)
    }
  }

  async function toggleRun(run: NewsRun) {
    if (openRun?.id === run.id) {
      setOpenRun(null)
      return
    }
    try {
      setOpenRun(await getNewsRun(token, run.id))
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err) })
    }
  }

  return (
    <div className="cf-page cf-page--wide">
      <div className="cf-panel">
        <PanelTitle
          title="NEWS記事の作成（建設中の建物）"
          sub="AIが調べてストックに保存した道央の建設中の建物から、ランダムに選んで1物件につき1本の下書きを作成します。紹介済みの物件は自動で除外されます。公開は内容を確認してから行ってください。"
          action={
            <button type="button" className="cf-btn cf-btn--outline cf-btn--sm" onClick={onOpenHistory}>
              物件ストック・履歴
            </button>
          }
        />
        {stock && (
          <p className="cf-news-muted" style={{ margin: '0 0 12px' }}>
            ストックで待機中の物件：<strong>{stock.waiting}件</strong>
            {stock.search.running
              ? '（いま追加の物件を検索しています）'
              : stock.waiting < count
                ? '（足りない分は、作成の前にAIが検索して追加します。その分だけ時間がかかります）'
                : '（検索なしですぐに作成を始めます）'}
          </p>
        )}
        <div className="cf-grid-3">
          <Field label="作成する記事数" required hint={`1〜${MAX_COUNT}件（1件＝1物件）`}>
            <input
              className="cf-input"
              type="number"
              min={1}
              max={MAX_COUNT}
              value={count}
              onChange={(e) => setCount(Math.max(1, Math.min(MAX_COUNT, Number(e.target.value) || 1)))}
            />
          </Field>
          <Field label="店舗タグ" hint="WordPressの投稿に付ける店舗タグ（記事ごとに変更できます）">
            <select className="cf-select" value={storeId} onChange={(e) => setStoreId(e.target.value)}>
              <option value="">付けない</option>
              {stores.map((s) => (
                <option key={s.id} value={s.id}>
                  {shortStoreName(s.name)}
                </option>
              ))}
            </select>
          </Field>
          <Field label="検索の希望（任意）" hint="例：札幌市内のマンションを優先">
            <input
              className="cf-input"
              value={note}
              maxLength={200}
              onChange={(e) => setNote(e.target.value)}
            />
          </Field>
        </div>
        <div className="cf-btnrow" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="cf-btn cf-btn--navy" onClick={start} disabled={starting}>
            <PlusIcon />
            {starting ? '開始しています…' : '生成を開始'}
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
          title="実行状況"
          sub={active ? '処理中の実行があります。5秒ごとに自動更新しています。' : undefined}
          action={
            <button type="button" className="cf-btn cf-btn--ghost cf-btn--sm" onClick={() => void load()}>
              <RefreshIcon />
              更新
            </button>
          }
        />
        {runs.length === 0 ? (
          <div className="cf-empty">まだ実行がありません。</div>
        ) : (
          <table className="cf-table cf-news-runs">
            <thead>
              <tr>
                <th>開始</th>
                <th>件数</th>
                <th>状態</th>
                <th>進捗</th>
                <th>結果</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => {
                const st = RUN_STATUS[run.status] || { label: run.status, cls: 'gray' }
                return (
                  <tr key={run.id} className={openRun?.id === run.id ? 'is-selected' : ''}>
                    <td>{formatJaDateTime(run.created_at)}</td>
                    <td>
                      {run.requested_count}件
                      <div className="cf-table__sub">タグ：{storeName(run.store_id)}</div>
                    </td>
                    <td>
                      <span className={`cf-badge cf-badge--${st.cls}`}>
                        {isRunActive(run.status) && <span className="cf-spinner cf-spinner--navy cf-news-spin" />}
                        {st.label}
                      </span>
                    </td>
                    <td className="cf-news-runs__msg">
                      {run.error ? (
                        <span className="cf-news-error">{explainWorkflowError(run.error)}</span>
                      ) : (
                        run.progress?.message
                      )}
                    </td>
                    <td>
                      下書き {run.counts.draft + run.counts.published}
                      {run.counts.generating > 0 && <> ／ 作成中 {run.counts.generating}</>}
                      {run.counts.failed > 0 && <> ／ 失敗 {run.counts.failed}</>}
                    </td>
                    <td>
                      <button type="button" className="cf-btn cf-btn--outline cf-btn--sm" onClick={() => toggleRun(run)}>
                        {openRun?.id === run.id ? '閉じる' : '詳細'}
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}

        {openRun && (
          <div className="cf-subcard" style={{ marginTop: 14 }}>
            {openRun.usage?.by_model && Object.keys(openRun.usage.by_model).length > 0 && (
              <p className="cf-news-muted" style={{ marginTop: 0 }}>
                AI利用量：
                {Object.entries(openRun.usage.by_model)
                  .map(
                    ([model, u]) =>
                      `${model} 入力${u.input_tokens.toLocaleString()}・出力${u.output_tokens.toLocaleString()}トークン（${u.calls}回）`,
                  )
                  .join(' ／ ')}
                {' ／ '}Web検索 {openRun.usage.web_searches ?? 0}回
              </p>
            )}
            <div className="cf-subcard__title">調査した候補（{openRun.candidates.length}件）</div>
            {openRun.candidates.length === 0 ? (
              <p className="cf-news-muted">候補はまだありません。</p>
            ) : (
              <ul className="cf-news-candidates">
                {openRun.candidates.map((c, i) => (
                  <li key={`${c.name}-${i}`}>
                    <span
                      className={`cf-badge cf-badge--${
                        c.outcome === 'adopted' ? 'green' : c.outcome === 'spare' ? 'navyline' : 'outline-gray'
                      }`}
                    >
                      {c.outcome === 'adopted' ? '採用' : c.outcome === 'spare' ? 'ストック' : '対象外'}
                    </span>
                    <strong>{c.name}</strong>
                    {c.address && <span className="cf-news-muted">（{c.address}）</span>}
                    {c.outcome !== 'adopted' && <span className="cf-news-muted"> — {c.reason}</span>}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>

      <div className="cf-panel">
        <PanelTitle
          title="NEWS下書き"
          action={
            <select
              className="cf-select"
              style={{ width: 160 }}
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value)
                setPage(1)
              }}
            >
              <option value="">すべての状態</option>
              {Object.entries(NEWS_STATUS).map(([key, v]) => (
                <option key={key} value={key}>
                  {v.label}
                </option>
              ))}
            </select>
          }
        />
        {loading ? (
          <div className="cf-empty">読み込み中…</div>
        ) : articles.length === 0 ? (
          <div className="cf-empty">下書きはまだありません。上の「生成を開始」から作成できます。</div>
        ) : (
          <div className="cf-news-list">
            {articles.map((a) => {
              const st = NEWS_STATUS[a.status] || { label: a.status, cls: 'gray' }
              const clickable = a.status === 'DRAFT' || a.status === 'PUBLISHED'
              return (
                <button
                  type="button"
                  key={a.id}
                  className="cf-news-item"
                  onClick={() => clickable && onOpenArticle(a.id)}
                  disabled={!clickable}
                  title={a.error || undefined}
                >
                  <span className="cf-news-item__thumb">
                    {a.thumb_url ? <img src={a.thumb_url} alt="" referrerPolicy="no-referrer" /> : <span>画像未確定</span>}
                  </span>
                  <span className="cf-news-item__main">
                    <span className="cf-news-item__title">{a.title || a.property_name || '（作成中）'}</span>
                    <span className="cf-news-item__meta">
                      {a.property_name && <>物件：{a.property_name}　</>}
                      確認日：{a.checked_on || '—'}　店舗タグ：{storeName(a.store_id)}　更新：
                      {formatJaDateTime(a.updated_at)}
                    </span>
                    {a.status === 'FAILED' && a.error && <span className="cf-news-error">{a.error}</span>}
                  </span>
                  <span className="cf-news-item__badges">
                    <span className={`cf-badge cf-badge--${st.cls}`}>
                      {a.status === 'GENERATING' && <span className="cf-spinner cf-spinner--navy cf-news-spin" />}
                      {st.label}
                    </span>
                    {clickable && a.image_status === 'UNDECIDED' && (
                      <span className="cf-badge cf-badge--amber">画像未確定</span>
                    )}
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
