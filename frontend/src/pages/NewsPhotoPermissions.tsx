import { useCallback, useEffect, useState } from 'react'
import {
  listPhotoPermissions,
  revokePhotoPermission,
  savePhotoPermission,
  type PhotoPermission,
} from '../api'
import { explainWorkflowError } from '../lib/format'
import { Banner, Field, PanelTitle } from '../ui/Layout'

function todayJst(): string {
  return new Date(Date.now() + 9 * 3600_000).toISOString().slice(0, 10)
}

/** Record a permission the site's owner has already given (nothing is sent). */
export function PhotoPermissionForm({
  token,
  site = '',
  siteName = '',
  onSaved,
}: {
  token: string
  site?: string
  siteName?: string
  onSaved: (saved: PhotoPermission) => void | Promise<void>
}) {
  const empty = { site, site_name: siteName, credit: siteName, terms: '', granted_by: '', granted_on: todayJst() }
  const [form, setForm] = useState(empty)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const set = (key: keyof typeof form) => (e: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [key]: e.target.value }))
  const ready = form.site.trim() && form.credit.trim() && form.granted_by.trim() && form.granted_on

  async function save() {
    setBusy(true)
    setError('')
    try {
      const saved = await savePhotoPermission(token, form)
      setForm(empty)
      await onSaved(saved)
    } catch (err) {
      setError(explainWorkflowError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="cf-subcard" style={{ marginTop: 10 }}>
      <div className="cf-subcard__title">許可をもらったサイトを登録</div>
      <Field label="サイトのURL" required>
        <input className="cf-input" value={form.site} placeholder="https://example.jp/" onChange={set('site')} />
      </Field>
      <Field label="写真の下の表記（写真提供：○○）" required>
        <input className="cf-input" value={form.credit} maxLength={200} onChange={set('credit')} />
      </Field>
      <Field label="許可をくれた方・連絡方法" required>
        <input
          className="cf-input"
          value={form.granted_by}
          maxLength={200}
          placeholder="例：広報 ○○様（メール）"
          onChange={set('granted_by')}
        />
      </Field>
      <Field label="許可日" required>
        <input className="cf-input" type="date" value={form.granted_on} max={todayJst()} onChange={set('granted_on')} />
      </Field>
      <Field label="使用条件">
        <input
          className="cf-input"
          value={form.terms}
          maxLength={500}
          placeholder="例：NEWSの記事のみ、リンクを付ける"
          onChange={set('terms')}
        />
      </Field>
      {error && <p className="cf-news-error">{error}</p>}
      <div className="cf-btnrow" style={{ justifyContent: 'flex-end' }}>
        <button type="button" className="cf-btn cf-btn--navy cf-btn--sm" onClick={save} disabled={busy || !ready}>
          {busy ? '登録中…' : '許可を登録'}
        </button>
      </div>
    </div>
  )
}

/** Panel on the history screen: every recorded permission. */
export default function NewsPhotoPermissions({ token, canEdit }: { token: string; canEdit: boolean }) {
  const [items, setItems] = useState<PhotoPermission[]>([])
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)

  const load = useCallback(async () => {
    try {
      setItems(await listPhotoPermissions(token))
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err) })
    }
  }, [token])

  useEffect(() => {
    void load()
  }, [load])

  async function revoke(item: PhotoPermission) {
    setMessage(null)
    try {
      await revokePhotoPermission(token, item.id)
      await load()
    } catch (err) {
      setMessage({ kind: 'error', text: explainWorkflowError(err) })
    }
  }

  return (
    <div className="cf-panel">
      <PanelTitle
        title="写真の使用許可をもらったサイト"
        sub="登録したサイトに物件の写真があると、記事の画像候補に自動で出ます。登録していないサイトの写真は使いません。"
      />
      {message && <Banner kind={message.kind}>{message.text}</Banner>}
      {items.length === 0 ? (
        <p className="cf-news-muted">まだ登録がありません。記事画面の「許可のお願い文をコピー」から依頼し、許可をもらったら登録してください。</p>
      ) : (
        <ul className="cf-news-sources">
          {items.map((p) => (
            <li key={p.id}>
              <span className={`cf-badge cf-badge--${p.is_active ? 'green' : 'gray'}`}>
                {p.is_active ? '使用可' : '停止中'}
              </span>
              <a href={`https://${p.domain}/`} target="_blank" rel="noreferrer">
                {p.site_name || p.domain}
              </a>
              <div className="cf-news-muted">
                写真提供：{p.credit} ／ {p.granted_by} ／ 許可日 {p.granted_on}
                {p.terms && <> ／ 条件：{p.terms}</>}
              </div>
              {canEdit && p.is_active && (
                <button
                  type="button"
                  className="cf-btn cf-btn--ghost cf-btn--sm"
                  style={{ marginTop: 6 }}
                  onClick={() => void revoke(p)}
                >
                  使用をやめる
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {canEdit && (
        <PhotoPermissionForm
          token={token}
          onSaved={async (saved) => {
            setMessage({ kind: 'ok', text: `${saved.site_name || saved.domain} を登録しました。` })
            await load()
          }}
        />
      )}
    </div>
  )
}
