import { useCallback, useEffect, useRef, useState } from 'react'
import {
  createNewsProperty,
  getNewsStock,
  listNewsProperties,
  searchNewsStock,
  setNewsPropertyInStock,
  setNewsPropertyReleased,
  type NewsProperty,
  type NewsStockSummary,
} from '../api'
import { explainWorkflowError, formatJaDate } from '../lib/format'
import { SearchIcon } from '../ui/Icons'
import { Banner, Field, Pager, PanelTitle } from '../ui/Layout'
import NewsPhotoPermissions from './NewsPhotoPermissions'

const PAGE_SIZE = 50
/** While a search runs, look again this often. */
const POLL_MS = 8000

const STATUS_LABEL: Record<string, { label: string; cls: string }> = {
  STOCK: { label: 'ストック（待機中）', cls: 'green' },
  LATER: { label: '着工待ち', cls: 'amber' },
  REJECTED: { label: '対象外', cls: 'outline-gray' },
  RESERVED: { label: '記事作成中', cls: 'navyline' },
  USED: { label: '紹介済み', cls: 'gray' },
  RELEASED: { label: '解除済み（再候補可）', cls: 'outline-green' },
}

const FILTERS: { value: string; label: string }[] = [
  { value: '', label: 'すべて' },
  { value: 'STOCK', label: 'ストック（待機中）' },
  { value: 'LATER', label: '着工待ち' },
  { value: 'RESERVED', label: '記事作成中' },
  { value: 'USED', label: '紹介済み' },
  { value: 'REJECTED', label: '対象外' },
  { value: 'RELEASED', label: '解除済み' },
]

const SOURCE_LABEL: Record<string, string> = {
  research: 'AI検索',
  manual: '手動登録',
  news_post: '自社NEWSで掲載済み',
}

/** One line that says what the last search found. */
function describeSearch(result: NewsStockSummary['search']['last_result']): string {
  const parts = [`追加 ${result.added ?? 0}件`]
  if (result.later) parts.push(`着工待ち ${result.later}件`)
  if (result.rejected) parts.push(`対象外 ${result.rejected}件`)
  if (result.covered) parts.push(`自社NEWSで掲載済み ${result.covered}件`)
  if (result.known) parts.push(`登録済みと重複 ${result.known}件`)
  return parts.join('／')
}

export default function NewsHistoryPage({
  token,
  canRelease,
  onOpenArticle,
}: {
  token: string
  canRelease: boolean
  onOpenArticle: (id: string) => void
}) {
  const [items, setItems] = useState<NewsProperty[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [keyword, setKeyword] = useState('')
  const [applied, setApplied] = useState('')
  const [status, setStatus] = useState('')
  const [stock, setStock] = useState<NewsStockSummary | null>(null)
  const [form, setForm] = useState({ name: '', address: '', official_url: '', note: '' })
  const [busy, setBusy] = useState(false)
  const [starting, setStarting] = useState(false)
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const wasRunning = useRef(false)

  const load = useCallback(async () => {
    try {
      const res = await listNewsProperties(token, {
        keyword: applied || undefined,
        status: status || undefined,
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      })
      setItems(res.items)
      setTotal(res.total)
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err) })
    }
  }, [token, applied, status, page])

  const loadStock = useCallback(async () => {
    try {
      const s = await getNewsStock(token)
      setStock(s)
      return s
    } catch {
      return null // the list below still works without the summary
    }
  }, [token])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    void loadStock()
  }, [loadStock])

  // While a search runs, keep looking; when it ends, show what it added.
  const running = stock?.search.running ?? false
  useEffect(() => {
    if (wasRunning.current && !running) void load()
    wasRunning.current = running
    if (!running) return
    const timer = window.setInterval(() => void loadStock(), POLL_MS)
    return () => window.clearInterval(timer)
  }, [running, load, loadStock])

  async function add() {
    if (!form.name.trim()) return
    setBusy(true)
    setMessage(null)
    try {
      await createNewsProperty(token, form)
      setForm({ name: '', address: '', official_url: '', note: '' })
      setMessage({ kind: 'ok', text: '紹介済みとして登録しました。今後の自動作成ではこの物件を除外します。' })
      await Promise.all([load(), loadStock()])
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err) })
    } finally {
      setBusy(false)
    }
  }

  async function act(run: () => Promise<unknown>) {
    setMessage(null)
    try {
      await run()
      await Promise.all([load(), loadStock()])
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err) })
    }
  }

  async function search() {
    setStarting(true)
    setMessage(null)
    try {
      await searchNewsStock(token)
      setMessage({
        kind: 'ok',
        text: '物件の検索を始めました。数分かかります。この画面を閉じても検索は続きます。',
      })
      await loadStock()
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err) })
    } finally {
      setStarting(false)
    }
  }

  return (
    <div className="cf-page cf-page--wide">
      <div className="cf-panel">
        <PanelTitle
          title="物件ストック・紹介履歴（建設中の物件）"
          sub="AIが調べた建設中の物件をここに保存します。記事を作成するときは、待機中の物件からランダムに選びます。記事にした物件は紹介済みとして残り、もう選ばれません。物件名の表記が違っても、名称と所在地で同じ物件と判定します。"
        />
        {message && (
          <div style={{ marginBottom: 14 }}>
            <Banner kind={message.kind}>{message.text}</Banner>
          </div>
        )}

        {stock && (
          <div className="cf-subcard" style={{ marginBottom: 14 }}>
            <div className="cf-news-stock">
              <div className="cf-news-stock__tile is-main">
                <div className="cf-news-stock__num">{stock.waiting}</div>
                <div className="cf-news-stock__label">待機中（すぐ記事にできます）</div>
              </div>
              <div className="cf-news-stock__tile">
                <div className="cf-news-stock__num">{stock.later}</div>
                <div className="cf-news-stock__label">着工待ち（着工の時期に自動で戻ります）</div>
              </div>
              <div className="cf-news-stock__tile">
                <div className="cf-news-stock__num">{stock.used}</div>
                <div className="cf-news-stock__label">紹介済み・作成中</div>
              </div>
              <div className="cf-news-stock__tile">
                <div className="cf-news-stock__num">{stock.rejected}</div>
                <div className="cf-news-stock__label">対象外（完成済み・エリア外など）</div>
              </div>
            </div>
            <div className="cf-news-stock__foot">
              <div className="cf-news-muted">
                {stock.search.running ? (
                  <>
                    <span className="cf-spinner cf-spinner--navy cf-news-spin" />
                    AIが建設中の物件を検索しています…（数分かかります）
                  </>
                ) : stock.search.last_error ? (
                  <span className="cf-news-error">
                    前回の検索は失敗しました：{explainWorkflowError(stock.search.last_error)}
                  </span>
                ) : stock.search.last_finished_at ? (
                  <>
                    前回の検索（{formatJaDate(stock.search.last_finished_at)}）：
                    {describeSearch(stock.search.last_result)}
                  </>
                ) : (
                  'まだ検索していません。最初の記事作成のとき、または下のボタンで検索します。'
                )}
                {stock.search.automatic && (
                  <div>
                    待機中が{stock.minimum}件より少なくなると、記事作成のあとに自動で検索して補充します。
                  </div>
                )}
              </div>
              {canRelease && (
                <button
                  type="button"
                  className="cf-btn cf-btn--navy cf-btn--sm"
                  onClick={search}
                  disabled={starting || stock.search.running}
                >
                  {stock.search.running ? '検索中…' : '新しい物件を検索'}
                </button>
              )}
            </div>
          </div>
        )}

        <div className="cf-subcard">
          <div className="cf-subcard__title">手動で登録（既に手作業で記事にした物件など）</div>
          <div className="cf-grid-2">
            <Field label="物件名" required>
              <input className="cf-input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </Field>
            <Field label="所在地">
              <input
                className="cf-input"
                value={form.address}
                placeholder="例：札幌市中央区北9条西24丁目"
                onChange={(e) => setForm({ ...form, address: e.target.value })}
              />
            </Field>
            <Field label="公式ページURL">
              <input
                className="cf-input"
                value={form.official_url}
                onChange={(e) => setForm({ ...form, official_url: e.target.value })}
              />
            </Field>
            <Field label="メモ">
              <input className="cf-input" value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} />
            </Field>
          </div>
          <div className="cf-btnrow" style={{ justifyContent: 'flex-end' }}>
            <button type="button" className="cf-btn cf-btn--navy" onClick={add} disabled={busy || !form.name.trim()}>
              {busy ? '登録中…' : '紹介済みとして登録'}
            </button>
          </div>
        </div>
      </div>

      <div className="cf-panel">
        <div className="cf-btnrow" style={{ marginBottom: 12 }}>
          <select
            className="cf-select"
            style={{ width: 200, maxWidth: '100%', flex: '0 0 auto' }}
            value={status}
            aria-label="状態で絞り込み"
            onChange={(e) => {
              setStatus(e.target.value)
              setPage(1)
            }}
          >
            {FILTERS.map((f) => (
              <option key={f.value} value={f.value}>
                {f.label}
              </option>
            ))}
          </select>
          <span className="cf-input-search" style={{ flex: 1 }}>
            <input
              className="cf-input"
              value={keyword}
              placeholder="物件名・所在地で検索"
              onChange={(e) => setKeyword(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  setApplied(keyword.trim())
                  setPage(1)
                }
              }}
            />
            <SearchIcon />
          </span>
          <span className="cf-news-muted">{total}件</span>
        </div>
        {items.length === 0 ? (
          <div className="cf-empty">
            {status || applied ? '条件に合う物件はありません。' : '物件はまだありません。'}
          </div>
        ) : (
          <table className="cf-table">
            <thead>
              <tr>
                <th>物件名</th>
                <th>所在地</th>
                <th>状態</th>
                <th>確認日</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {items.map((p) => {
                const st = STATUS_LABEL[p.status] || { label: p.status, cls: 'gray' }
                const c = p.candidate || {}
                const sources = c.sources || []
                const photos = (c.photos || []).length
                const link = p.official_url || sources[0]?.url
                const details = [
                  c.building_type,
                  c.completion && `竣工予定：${c.completion}`,
                  c.opening && `開業・入居予定：${c.opening}`,
                  sources.length > 0 && `参照元 ${sources.length}件`,
                  photos > 0 && `写真 ${photos}枚`,
                ].filter(Boolean)
                const waiting = p.status === 'STOCK' || p.status === 'LATER'
                return (
                  <tr key={p.id}>
                    <td>
                      <div className="cf-table__name">
                        {link ? (
                          <a href={link} target="_blank" rel="noreferrer">
                            {p.name}
                          </a>
                        ) : (
                          p.name
                        )}
                      </div>
                      {details.length > 0 && <div className="cf-table__sub">{details.join('／')}</div>}
                      {p.aliases.length > 0 && <div className="cf-table__sub">別表記：{p.aliases.join('、')}</div>}
                      {waiting && c.start_proof?.text && (
                        <div className="cf-table__sub">工事中の確認：「{c.start_proof.text}」</div>
                      )}
                      {p.note && <div className="cf-table__sub">{p.note}</div>}
                    </td>
                    <td>{p.address || '—'}</td>
                    <td>
                      <span className={`cf-badge cf-badge--${st.cls}`}>{st.label}</span>
                      <div className="cf-table__sub">{SOURCE_LABEL[p.source] || 'AI検索'}</div>
                      {p.status === 'LATER' && p.retry_after && (
                        <div className="cf-table__sub">{formatJaDate(p.retry_after)}以降に待機中へ</div>
                      )}
                    </td>
                    <td>{formatJaDate(p.checked_on || p.created_at)}</td>
                    <td>
                      <div className="cf-btnrow">
                        {p.post_url && (
                          <a className="cf-btn cf-btn--ghost cf-btn--sm" href={p.post_url} target="_blank" rel="noreferrer">
                            NEWS
                          </a>
                        )}
                        {p.first_article_id && (
                          <button
                            type="button"
                            className="cf-btn cf-btn--ghost cf-btn--sm"
                            onClick={() => onOpenArticle(p.first_article_id!)}
                          >
                            記事
                          </button>
                        )}
                        {canRelease && waiting && (
                          <button
                            type="button"
                            className="cf-btn cf-btn--outline cf-btn--sm"
                            onClick={() => act(() => setNewsPropertyInStock(token, p.id, false))}
                          >
                            対象外にする
                          </button>
                        )}
                        {canRelease && sources.length > 0 && (p.status === 'REJECTED' || p.status === 'USED') && (
                          <button
                            type="button"
                            className="cf-btn cf-btn--outline cf-btn--sm"
                            onClick={() => act(() => setNewsPropertyInStock(token, p.id, true))}
                          >
                            ストックに戻す
                          </button>
                        )}
                        {canRelease && (p.status === 'USED' || p.status === 'RELEASED') && (
                          <button
                            type="button"
                            className="cf-btn cf-btn--outline cf-btn--sm"
                            onClick={() => act(() => setNewsPropertyReleased(token, p.id, p.status !== 'RELEASED'))}
                          >
                            {p.status === 'RELEASED' ? '紹介済みに戻す' : '解除'}
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        <Pager page={page} pageCount={Math.ceil(total / PAGE_SIZE)} onChange={setPage} />
      </div>

      <NewsPhotoPermissions token={token} canEdit={canRelease} />
    </div>
  )
}
