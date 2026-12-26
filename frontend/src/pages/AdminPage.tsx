import { useCallback, useEffect, useState } from 'react'
import {
  createContentRule,
  createPersona,
  createPurchaseMethod,
  createStore,
  createUser,
  deleteContentRule,
  deletePersona,
  deletePurchaseMethod,
  deleteUser,
  listContentRules,
  listPersonas,
  listPurchaseMethods,
  listUsers,
  updateContentRule,
  updatePersona,
  updatePurchaseMethod,
  updateStore,
  updateUser,
  type ContentRule,
  type Persona,
  type PurchaseMethod,
  type Store,
  type User,
} from '../api'
import { explainWorkflowError, roleLabel } from '../lib/format'
import { PlusIcon, TrashIcon, UserIcon } from '../ui/Icons'
import { Banner, ConfirmDialog, Field, PanelTitle, Toggle } from '../ui/Layout'

const ROLE_OPTIONS = [
  { value: 'STORE_STAFF', label: '編集者' },
  { value: 'STORE_MANAGER', label: '店舗管理者' },
  { value: 'ADMIN', label: '管理者' },
]

type PersonaDraft = {
  id: string | null
  name: string
  system_prompt: string
  is_active: boolean
}

const NEW_PERSONA: PersonaDraft = { id: null, name: '', system_prompt: '', is_active: true }

type StoreDraft = {
  id: string | null
  name: string
  code: string
  sort_order: number
  is_active: boolean
}

type MethodDraft = {
  id: string | null
  label: string
  sort_order: number
  is_active: boolean
  requires_area: boolean
  linked_store_id: string
}

const NEW_STORE: StoreDraft = { id: null, name: '', code: '', sort_order: 0, is_active: true }
const NEW_METHOD: MethodDraft = {
  id: null,
  label: '',
  sort_order: 0,
  is_active: true,
  requires_area: false,
  linked_store_id: '',
}

type AccountForm = {
  id: string | null
  full_name: string
  email: string
  password: string
  role: string
  storeIds: string[]
  personaIds: string[]
  is_active: boolean
}

const NEW_ACCOUNT: AccountForm = {
  id: null,
  full_name: '',
  email: '',
  password: '',
  role: 'STORE_STAFF',
  storeIds: [],
  personaIds: [],
  is_active: true,
}

type CommonPromptDraft = {
  id: string | null
  value: string
  note: string
  is_active: boolean
}

const NEW_COMMON_PROMPT: CommonPromptDraft = {
  id: null,
  value: '',
  note: '',
  is_active: true,
}

export default function AdminPage({
  token,
  currentUser,
  stores,
  onPersonasChanged,
  onStoresChanged,
}: {
  token: string
  currentUser: User
  stores: Store[]
  onPersonasChanged: () => void
  onStoresChanged: () => void
}) {
  const [personas, setPersonas] = useState<Persona[]>([])
  const [methods, setMethods] = useState<PurchaseMethod[]>([])
  const [users, setUsers] = useState<User[]>([])
  const [commonRules, setCommonRules] = useState<ContentRule[]>([])
  const [draft, setDraft] = useState<PersonaDraft>(NEW_PERSONA)
  const [commonDraft, setCommonDraft] = useState<CommonPromptDraft>(NEW_COMMON_PROMPT)
  const [storeDraft, setStoreDraft] = useState<StoreDraft>(NEW_STORE)
  const [methodDraft, setMethodDraft] = useState<MethodDraft>(NEW_METHOD)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)

  const [account, setAccount] = useState<AccountForm>(NEW_ACCOUNT)

  const [personaToDelete, setPersonaToDelete] = useState<Persona | null>(null)
  const [commonToDelete, setCommonToDelete] = useState<ContentRule | null>(null)
  const [userToDelete, setUserToDelete] = useState<User | null>(null)

  const load = useCallback(async () => {
    setError('')
    try {
      const [p, u, m, common] = await Promise.all([
        listPersonas(token, true),
        listUsers(token),
        listPurchaseMethods(token),
        listContentRules(token, 'COMMON_PROMPT'),
      ])
      setPersonas(p)
      setUsers(u)
      setMethods(m)
      setCommonRules(common)
      setDraft((d) => (d.id ? d : p[0] ? toDraft(p[0]) : NEW_PERSONA))
      setCommonDraft((d) =>
        d.id ? d : common[0] ? toCommonDraft(common[0]) : NEW_COMMON_PROMPT,
      )
    } catch (err) {
      setError(explainWorkflowError(err, '管理データの取得に失敗しました'))
    }
  }, [token])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (account.role === 'ADMIN') return
    if (!account.storeIds.length && stores.length) {
      setAccount((a) => ({ ...a, storeIds: [stores[0].id] }))
    }
  }, [stores, account.storeIds, account.role])

  function toDraft(p: Persona): PersonaDraft {
    return {
      id: p.id,
      name: p.name,
      system_prompt: p.system_prompt || p.description || '',
      is_active: p.is_active !== false,
    }
  }

  function toCommonDraft(rule: ContentRule): CommonPromptDraft {
    return {
      id: rule.id,
      value: rule.value || '',
      note: rule.note || '',
      is_active: rule.is_active !== false,
    }
  }

  function toStoreDraft(s: Store): StoreDraft {
    return {
      id: s.id,
      name: s.name,
      code: s.code,
      sort_order: s.sort_order ?? 0,
      is_active: s.is_active !== false,
    }
  }

  function toMethodDraft(m: PurchaseMethod): MethodDraft {
    return {
      id: m.id,
      label: m.label,
      sort_order: m.sort_order,
      is_active: m.is_active !== false,
      requires_area: m.requires_area,
      linked_store_id: m.linked_store_id || '',
    }
  }

  function toAccountForm(u: User): AccountForm {
    return {
      id: u.id,
      full_name: u.full_name || '',
      email: u.email,
      password: '',
      role: u.role,
      storeIds: u.store_ids?.length
        ? [...u.store_ids]
        : u.store_id
          ? [u.store_id]
          : [],
      personaIds: (u.allowed_personas || []).map((p) => p.id),
      is_active: u.is_active !== false,
    }
  }

  async function saveStore() {
    if (!storeDraft.name.trim() || !storeDraft.code.trim()) {
      setError('店舗名とコードを入力してください')
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (storeDraft.id) {
        await updateStore(token, storeDraft.id, {
          name: storeDraft.name.trim(),
          sort_order: storeDraft.sort_order,
          is_active: storeDraft.is_active,
        })
        setNotice('店舗を更新しました。')
      } else {
        const created = await createStore(token, {
          name: storeDraft.name.trim(),
          code: storeDraft.code.trim(),
          sort_order: storeDraft.sort_order,
        })
        setStoreDraft(toStoreDraft(created))
        setNotice('店舗を作成しました。')
      }
      onStoresChanged()
      await load()
    } catch (err) {
      setError(explainWorkflowError(err, '店舗の保存に失敗しました'))
    } finally {
      setBusy(false)
    }
  }

  async function saveMethod() {
    if (!methodDraft.label.trim()) {
      setError('買取方法名を入力してください')
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const payload = {
        label: methodDraft.label.trim(),
        sort_order: methodDraft.sort_order,
        is_active: methodDraft.is_active,
        requires_area: methodDraft.requires_area,
        linked_store_id: methodDraft.linked_store_id || null,
      }
      if (methodDraft.id) {
        await updatePurchaseMethod(token, methodDraft.id, payload)
        setNotice('買取方法を更新しました。')
      } else {
        const created = await createPurchaseMethod(token, payload)
        setMethodDraft(toMethodDraft(created))
        setNotice('買取方法を作成しました。')
      }
      onStoresChanged()
      await load()
    } catch (err) {
      setError(explainWorkflowError(err, '買取方法の保存に失敗しました'))
    } finally {
      setBusy(false)
    }
  }

  async function confirmMethodDelete(id: string) {
    if (!window.confirm('この買取方法を削除しますか？')) return
    setBusy(true)
    try {
      await deletePurchaseMethod(token, id)
      if (methodDraft.id === id) setMethodDraft(NEW_METHOD)
      onStoresChanged()
      await load()
      setNotice('買取方法を削除しました。')
    } catch (err) {
      setError(explainWorkflowError(err, '買取方法の削除に失敗しました'))
    } finally {
      setBusy(false)
    }
  }

  async function savePersona() {
    if (!draft.name.trim()) {
      setError('人格名を入力してください')
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (draft.id) {
        await updatePersona(token, draft.id, {
          name: draft.name.trim(),
          system_prompt: draft.system_prompt,
          is_active: draft.is_active,
        })
        setNotice('AI人格を更新しました。')
      } else {
        const created = await createPersona(token, {
          name: draft.name.trim(),
          system_prompt: draft.system_prompt,
        })
        setDraft(toDraft(created))
        setNotice('AI人格を作成しました。')
      }
      await load()
      onPersonasChanged()
    } catch (err) {
      setError(explainWorkflowError(err, 'AI人格の保存に失敗しました'))
    } finally {
      setBusy(false)
    }
  }

  async function confirmPersonaDelete() {
    if (!personaToDelete) return
    setBusy(true)
    try {
      await deletePersona(token, personaToDelete.id)
      if (draft.id === personaToDelete.id) setDraft(NEW_PERSONA)
      setPersonaToDelete(null)
      await load()
      onPersonasChanged()
    } catch (err) {
      setError(explainWorkflowError(err, 'AI人格の削除に失敗しました'))
    } finally {
      setBusy(false)
    }
  }

  async function saveCommonPrompt() {
    if (!commonDraft.value.trim()) {
      setError('共通プロンプトの内容を入力してください')
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (commonDraft.id) {
        await updateContentRule(token, commonDraft.id, {
          value: commonDraft.value.trim(),
          note: commonDraft.note.trim(),
          is_active: commonDraft.is_active,
        })
        setNotice('共通プロンプトを更新しました。')
      } else {
        const created = await createContentRule(token, {
          rule_type: 'COMMON_PROMPT',
          value: commonDraft.value.trim(),
          note: commonDraft.note.trim() || '全人格共通',
          store_id: null,
        })
        setCommonDraft(toCommonDraft(created))
        setNotice('共通プロンプトを追加しました。')
      }
      await load()
    } catch (err) {
      setError(explainWorkflowError(err, '共通プロンプトの保存に失敗しました'))
    } finally {
      setBusy(false)
    }
  }

  async function confirmCommonDelete() {
    if (!commonToDelete) return
    setBusy(true)
    try {
      await deleteContentRule(token, commonToDelete.id)
      if (commonDraft.id === commonToDelete.id) setCommonDraft(NEW_COMMON_PROMPT)
      setCommonToDelete(null)
      await load()
      setNotice('共通プロンプトを削除しました。')
    } catch (err) {
      setError(explainWorkflowError(err, '共通プロンプトの削除に失敗しました'))
    } finally {
      setBusy(false)
    }
  }

  async function saveAccount() {
    if (!account.full_name.trim()) {
      setError('アカウント名を入力してください')
      return
    }
    if (!account.id && (!account.email.trim() || account.password.length < 8)) {
      setError('メールアドレスと8文字以上のパスワードを入力してください')
      return
    }
    if (account.role !== 'ADMIN' && account.storeIds.length === 0) {
      setError('所属店舗を1つ以上選択してください')
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (account.id) {
        await updateUser(token, account.id, {
          full_name: account.full_name.trim(),
          role: account.role,
          store_id: account.role === 'ADMIN' ? null : account.storeIds[0] || null,
          store_ids: account.role === 'ADMIN' ? [] : account.storeIds,
          allowed_persona_ids: account.personaIds,
          is_active: account.is_active,
          ...(account.password.length >= 8 ? { password: account.password } : {}),
        })
        setNotice('アカウントを更新しました。')
      } else {
        await createUser(token, {
          email: account.email.trim(),
          password: account.password,
          full_name: account.full_name.trim(),
          role: account.role,
          store_id: account.role === 'ADMIN' ? null : account.storeIds[0] || null,
          store_ids: account.role === 'ADMIN' ? [] : account.storeIds,
          allowed_persona_ids: account.personaIds,
        })
        setAccount(NEW_ACCOUNT)
        setNotice('アカウントを発行しました。')
      }
      await load()
    } catch (err) {
      setError(
        explainWorkflowError(err, account.id ? 'アカウントの更新に失敗しました' : 'アカウントの発行に失敗しました'),
      )
    } finally {
      setBusy(false)
    }
  }

  async function confirmUserDelete() {
    if (!userToDelete) return
    setBusy(true)
    try {
      await deleteUser(token, userToDelete.id)
      setUserToDelete(null)
      await load()
    } catch (err) {
      setError(explainWorkflowError(err, 'アカウントの削除に失敗しました'))
    } finally {
      setBusy(false)
    }
  }

  function personaSummary(u: User) {
    const list = u.allowed_personas || []
    if (!list.length) return 'すべての AI 人格'
    if (list.length === 1) return list[0].name
    return `${list[0].name} … 他 ${list.length - 1} 人`
  }

  function storeSummary(u: User) {
    if (u.role === 'ADMIN') return '全店舗'
    const list = u.allowed_stores?.length
      ? u.allowed_stores
      : (u.store_ids || []).map((id) => ({
          id,
          name: stores.find((s) => s.id === id)?.name || id.slice(0, 8),
        }))
    if (!list.length && u.store_id) {
      const name = stores.find((s) => s.id === u.store_id)?.name || '1店舗'
      return name
    }
    if (!list.length) return '未設定'
    if (list.length === 1) return list[0].name
    return `${list[0].name} … 他 ${list.length - 1} 店舗`
  }

  return (
    <div className="cf-page cf-page--wide cf-page--admin">
      {error && <Banner kind="error">{error}</Banner>}
      {notice && <Banner kind="ok">{notice}</Banner>}

      <div className="cf-panel">
        <PanelTitle title="AI 人格管理" />
        <div className="cf-split">
          <div className="cf-subcard">
            <h3 className="cf-subcard__title">AI 人格一覧</h3>
            <div className="cf-table-wrap">
            <table className="cf-table">
              <thead>
                <tr>
                  <th className="cf-col-name">人格名</th>
                  <th>ステータス</th>
                  <th className="cf-col-action" aria-label="操作" />
                </tr>
              </thead>
              <tbody>
                {personas.length === 0 && (
                  <tr>
                    <td colSpan={3} style={{ color: 'var(--muted)' }}>
                      AI人格が登録されていません。
                    </td>
                  </tr>
                )}
                {personas.map((p) => (
                  <tr
                    key={p.id}
                    className={`is-clickable${draft.id === p.id ? ' is-selected' : ''}`}
                    onClick={() => setDraft(toDraft(p))}
                  >
                    <td>
                      <div className="cf-table__cellflex">
                        <span className="cf-table__avatar">
                          <UserIcon />
                        </span>
                        <span className="cf-table__name">{p.name}</span>
                      </div>
                    </td>
                    <td>
                      <span
                        className={`cf-badge ${
                          p.is_active === false ? 'cf-badge--outline-gray' : 'cf-badge--outline-green'
                        }`}
                      >
                        {p.is_active === false ? '停止' : '有効'}
                      </span>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="cf-iconbtn"
                        aria-label={`${p.name} を削除`}
                        onClick={(e) => {
                          e.stopPropagation()
                          setPersonaToDelete(p)
                        }}
                      >
                        <TrashIcon />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
          </div>

          <div className="cf-subcard">
            <div className="cf-admin-head">
              <h3 className="cf-subcard__title">AI 人格詳細</h3>
              <button
                type="button"
                className="cf-btn cf-btn--navy cf-btn--sm"
                onClick={() => setDraft(NEW_PERSONA)}
              >
                <PlusIcon />
                新規人格を作成
              </button>
            </div>
            <Field label="人格名">
              <input
                className="cf-input"
                value={draft.name}
                placeholder="例：パワトレおじさん"
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              />
            </Field>
            <Field
              label="人格プロンプト"
              hint="この人格が記事を書くときの口調・視点・禁止事項などを指定します。"
            >
              <textarea
                className="cf-textarea"
                style={{ minHeight: 210 }}
                value={draft.system_prompt}
                onChange={(e) => setDraft({ ...draft, system_prompt: e.target.value })}
              />
            </Field>
            <div className="cf-admin-actions">
              <Toggle
                label="ステータス"
                checked={draft.is_active}
                onChange={(v) => setDraft({ ...draft, is_active: v })}
              />
              <button
                type="button"
                className="cf-btn cf-btn--navy"
                onClick={savePersona}
                disabled={busy}
              >
                保存する
              </button>
            </div>
          </div>
        </div>
      </div>

      <div className="cf-panel">
        <PanelTitle
          title="共通プロンプト（全人格）"
          sub="事実・禁止・必須のみ。口調や構成は書かない（人格差を保つため）"
        />
        <div className="cf-split">
          <div className="cf-subcard">
            <h3 className="cf-subcard__title">登録済みの共通ルール</h3>
            <div className="cf-table-wrap">
              <table className="cf-table">
                <thead>
                  <tr>
                    <th>内容</th>
                    <th className="cf-col-narrow">状態</th>
                    <th className="cf-col-action" aria-label="操作" />
                  </tr>
                </thead>
                <tbody>
                  {commonRules.length === 0 && (
                    <tr>
                      <td colSpan={3} style={{ color: 'var(--muted)' }}>
                        まだ共通プロンプトがありません。右側から追加できます。
                      </td>
                    </tr>
                  )}
                  {commonRules.map((rule) => (
                    <tr
                      key={rule.id}
                      className={`is-clickable${commonDraft.id === rule.id ? ' is-selected' : ''}`}
                      onClick={() => setCommonDraft(toCommonDraft(rule))}
                    >
                      <td>
                        <div className="cf-table__name" style={{ whiteSpace: 'pre-wrap' }}>
                          {rule.value.length > 120 ? `${rule.value.slice(0, 120)}…` : rule.value}
                        </div>
                        {rule.note ? <div className="cf-table__sub">{rule.note}</div> : null}
                      </td>
                      <td>
                        <span
                          className={`cf-badge ${
                            rule.is_active === false
                              ? 'cf-badge--outline-gray'
                              : 'cf-badge--outline-green'
                          }`}
                        >
                          {rule.is_active === false ? '停止' : '有効'}
                        </span>
                      </td>
                      <td>
                        <button
                          type="button"
                          className="cf-iconbtn"
                          aria-label="共通プロンプトを削除"
                          onClick={(e) => {
                            e.stopPropagation()
                            setCommonToDelete(rule)
                          }}
                        >
                          <TrashIcon />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="cf-subcard">
            <div className="cf-admin-head">
              <h3 className="cf-subcard__title">
                {commonDraft.id ? '共通プロンプト編集' : '共通プロンプト追加'}
              </h3>
              <button
                type="button"
                className="cf-btn cf-btn--navy cf-btn--sm"
                onClick={() => setCommonDraft(NEW_COMMON_PROMPT)}
              >
                <PlusIcon />
                新規追加
              </button>
            </div>
            <Field
              label="共通プロンプト"
              hint="例：電線とVVFは同義群として対比しない／価格や保証は書かない。口調・冒頭定型・段落構成は書かないでください。"
            >
              <textarea
                className="cf-textarea"
                style={{ minHeight: 160 }}
                value={commonDraft.value}
                placeholder={
                  '例：\n・電線 / VVF / VCTF / IV / CV は同じ商品群として扱い、別物対比をしない\n・画像に複数規格が写っている場合は全ての規格を本文で触れる'
                }
                onChange={(e) => setCommonDraft({ ...commonDraft, value: e.target.value })}
              />
            </Field>
            <Field label="メモ（任意）">
              <input
                className="cf-input"
                value={commonDraft.note}
                placeholder="社内メモ"
                onChange={(e) => setCommonDraft({ ...commonDraft, note: e.target.value })}
              />
            </Field>
            <p className="cf-section__note" style={{ marginTop: 0 }}>
              共通プロンプトは「守るべき事実・禁止・必須」だけに使います。ギャル／おじさん／速報などの口調や記事の型は、各AI人格側の設定が優先されます。
            </p>
            <div className="cf-admin-actions">
              <Toggle
                label="有効"
                checked={commonDraft.is_active}
                onChange={(v) => setCommonDraft({ ...commonDraft, is_active: v })}
              />
              <button
                type="button"
                className="cf-btn cf-btn--navy"
                onClick={saveCommonPrompt}
                disabled={busy}
              >
                保存する
              </button>
            </div>
          </div>
        </div>
      </div>

      <div className="cf-panel">
        <PanelTitle title="店舗管理" sub="掲載店舗の追加・並び順・有効/無効" />
        <div className="cf-split">
          <div className="cf-subcard">
            <h3 className="cf-subcard__title">店舗一覧</h3>
            <div className="cf-table-wrap">
            <table className="cf-table">
              <thead>
                <tr>
                  <th className="cf-col-name">店舗名</th>
                  <th className="cf-col-narrow">順序</th>
                  <th className="cf-col-narrow">状態</th>
                </tr>
              </thead>
              <tbody>
                {stores.map((s) => (
                  <tr
                    key={s.id}
                    className={`is-clickable${storeDraft.id === s.id ? ' is-selected' : ''}`}
                    onClick={() => setStoreDraft(toStoreDraft(s))}
                  >
                    <td>
                      <div className="cf-table__name">{s.name}</div>
                      <div className="cf-table__sub">{s.code}</div>
                    </td>
                    <td>{s.sort_order ?? 0}</td>
                    <td>
                      <span
                        className={`cf-badge ${
                          s.is_active === false ? 'cf-badge--outline-gray' : 'cf-badge--outline-green'
                        }`}
                      >
                        {s.is_active === false ? '停止' : '有効'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
          </div>
          <div className="cf-subcard">
            <div className="cf-admin-head">
              <h3 className="cf-subcard__title">店舗詳細</h3>
              <button
                type="button"
                className="cf-btn cf-btn--navy cf-btn--sm"
                onClick={() => setStoreDraft(NEW_STORE)}
              >
                <PlusIcon />
                新規店舗
              </button>
            </div>
            <Field label="店舗名">
              <input
                className="cf-input"
                value={storeDraft.name}
                onChange={(e) => setStoreDraft({ ...storeDraft, name: e.target.value })}
              />
            </Field>
            <Field label="コード" hint="英数字（作成後は変更不可）">
              <input
                className="cf-input"
                value={storeDraft.code}
                disabled={Boolean(storeDraft.id)}
                onChange={(e) => setStoreDraft({ ...storeDraft, code: e.target.value })}
              />
            </Field>
            <Field label="表示順">
              <input
                className="cf-input"
                type="number"
                value={storeDraft.sort_order}
                onChange={(e) =>
                  setStoreDraft({ ...storeDraft, sort_order: Number(e.target.value) || 0 })
                }
              />
            </Field>
            <div className="cf-admin-actions">
              <Toggle
                label="有効"
                checked={storeDraft.is_active}
                onChange={(v) => setStoreDraft({ ...storeDraft, is_active: v })}
              />
              <button
                type="button"
                className="cf-btn cf-btn--navy"
                onClick={saveStore}
                disabled={busy}
              >
                保存する
              </button>
            </div>
          </div>
        </div>
      </div>

      <div className="cf-panel">
        <PanelTitle
          title="買取方法管理"
          sub="出張→デリパワ、宅配→宅配買取 など掲載店舗の自動紐付け"
        />
        <div className="cf-split">
          <div className="cf-subcard">
            <h3 className="cf-subcard__title">買取方法一覧</h3>
            <div className="cf-table-wrap">
            <table className="cf-table">
              <thead>
                <tr>
                  <th className="cf-col-name">方法名</th>
                  <th className="cf-col-linked">紐付け店舗</th>
                  <th className="cf-col-action" aria-label="操作" />
                </tr>
              </thead>
              <tbody>
                {methods.map((m) => {
                  const linked = stores.find((s) => s.id === m.linked_store_id)
                  return (
                    <tr
                      key={m.id}
                      className={`is-clickable${methodDraft.id === m.id ? ' is-selected' : ''}`}
                      onClick={() => setMethodDraft(toMethodDraft(m))}
                    >
                      <td>
                        <div className="cf-table__name">{m.label}</div>
                        {m.requires_area && (
                          <div className="cf-table__sub">買取地区入力あり</div>
                        )}
                      </td>
                      <td>{linked?.name || '（店舗選択）'}</td>
                      <td>
                        <button
                          type="button"
                          className="cf-iconbtn"
                          aria-label={`${m.label} を削除`}
                          onClick={(e) => {
                            e.stopPropagation()
                            void confirmMethodDelete(m.id)
                          }}
                        >
                          <TrashIcon />
                        </button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            </div>
          </div>
          <div className="cf-subcard">
            <div className="cf-admin-head">
              <h3 className="cf-subcard__title">買取方法詳細</h3>
              <button
                type="button"
                className="cf-btn cf-btn--navy cf-btn--sm"
                onClick={() => setMethodDraft(NEW_METHOD)}
              >
                <PlusIcon />
                新規追加
              </button>
            </div>
            <Field label="方法名">
              <input
                className="cf-input"
                placeholder="例：出張"
                value={methodDraft.label}
                onChange={(e) => setMethodDraft({ ...methodDraft, label: e.target.value })}
              />
            </Field>
            <Field label="表示順">
              <input
                className="cf-input"
                type="number"
                value={methodDraft.sort_order}
                onChange={(e) =>
                  setMethodDraft({ ...methodDraft, sort_order: Number(e.target.value) || 0 })
                }
              />
            </Field>
            <Field label="掲載店舗（自動紐付け）" hint="未設定の場合は記事作成時に店舗を選択">
              <select
                className="cf-select"
                value={methodDraft.linked_store_id}
                onChange={(e) =>
                  setMethodDraft({ ...methodDraft, linked_store_id: e.target.value })
                }
              >
                <option value="">（選択式 — 店頭など）</option>
                {stores.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            </Field>
            <div className="cf-admin-actions">
              <Toggle
                label="買取地区入力"
                checked={methodDraft.requires_area}
                onChange={(v) => setMethodDraft({ ...methodDraft, requires_area: v })}
              />
              <Toggle
                label="有効"
                checked={methodDraft.is_active}
                onChange={(v) => setMethodDraft({ ...methodDraft, is_active: v })}
              />
              <button
                type="button"
                className="cf-btn cf-btn--navy"
                onClick={saveMethod}
                disabled={busy}
              >
                保存する
              </button>
            </div>
          </div>
        </div>
      </div>

      <div className="cf-panel">
        <PanelTitle title="アカウント管理" />
        <div className="cf-split cf-split--narrow-left">
          <div className="cf-subcard">
            <div className="cf-admin-head">
              <h3 className="cf-subcard__title">
                {account.id ? 'アカウント編集' : '新規アカウント発行'}
              </h3>
              {account.id && (
                <button
                  type="button"
                  className="cf-btn cf-btn--ghost cf-btn--sm"
                  onClick={() => setAccount(NEW_ACCOUNT)}
                >
                  新規発行に切替
                </button>
              )}
            </div>
            <Field label="アカウント名">
              <input
                className="cf-input"
                placeholder="テスト太郎"
                value={account.full_name}
                onChange={(e) => setAccount({ ...account, full_name: e.target.value })}
              />
            </Field>
            <Field label="メールアドレス">
              <input
                className="cf-input"
                type="email"
                placeholder="test@test.com"
                value={account.email}
                disabled={Boolean(account.id)}
                onChange={(e) => setAccount({ ...account, email: e.target.value })}
              />
            </Field>
            <Field
              label={account.id ? 'パスワード（変更時のみ）' : 'パスワード'}
              hint={account.id ? '空欄のままなら変更しません' : '8文字以上'}
            >
              <input
                className="cf-input"
                type="password"
                placeholder="8文字以上で入力"
                value={account.password}
                onChange={(e) => setAccount({ ...account, password: e.target.value })}
              />
            </Field>
            <Field label="権限">
              <select
                className="cf-select"
                value={account.role}
                onChange={(e) => setAccount({ ...account, role: e.target.value })}
              >
                {ROLE_OPTIONS.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.label}
                  </option>
                ))}
              </select>
            </Field>
            {account.role !== 'ADMIN' && (
              <Field
                label="所属店舗"
                hint="複数選択できます（管理画面には入れないスタッフ向け）。"
              >
                <div className="cf-checklist">
                  {stores.map((s) => (
                    <label className="cf-check" key={s.id}>
                      <input
                        type="checkbox"
                        checked={account.storeIds.includes(s.id)}
                        onChange={(e) =>
                          setAccount({
                            ...account,
                            storeIds: e.target.checked
                              ? [...account.storeIds, s.id]
                              : account.storeIds.filter((id) => id !== s.id),
                          })
                        }
                      />
                      {s.name}
                    </label>
                  ))}
                  {stores.length === 0 && (
                    <span style={{ color: 'var(--muted)', fontSize: 12 }}>
                      店舗が未登録です
                    </span>
                  )}
                </div>
              </Field>
            )}
            {account.id && (
              <Field label="ステータス">
                <Toggle
                  label="有効"
                  checked={account.is_active}
                  onChange={(v) => setAccount({ ...account, is_active: v })}
                />
              </Field>
            )}
            <Field label="利用可能な AI 人格" hint="未選択の場合はすべての人格を利用できます。">
              <div className="cf-checklist">
                {personas.map((p) => (
                  <label className="cf-check" key={p.id}>
                    <input
                      type="checkbox"
                      checked={account.personaIds.includes(p.id)}
                      onChange={(e) =>
                        setAccount({
                          ...account,
                          personaIds: e.target.checked
                            ? [...account.personaIds, p.id]
                            : account.personaIds.filter((id) => id !== p.id),
                        })
                      }
                    />
                    {p.name}
                  </label>
                ))}
                {personas.length === 0 && (
                  <span style={{ color: 'var(--muted)', fontSize: 12 }}>
                    AI人格が未登録です
                  </span>
                )}
              </div>
            </Field>
            <div style={{ display: 'flex', justifyContent: 'center', marginTop: 16 }}>
              <button
                type="button"
                className="cf-btn cf-btn--navy"
                onClick={saveAccount}
                disabled={busy}
              >
                {account.id ? '変更を保存' : 'アカウントを発行'}
              </button>
            </div>
          </div>

          <div className="cf-subcard">
            <h3 className="cf-subcard__title">アカウント一覧</h3>
            <div className="cf-table-wrap">
            <table className="cf-table cf-table--accounts">
              <thead>
                <tr>
                  <th className="cf-col-name">アカウント名／メールアドレス</th>
                  <th className="cf-col-narrow">権限</th>
                  <th>所属店舗</th>
                  <th>利用可能な AI 人格</th>
                  <th className="cf-col-action" aria-label="操作" />
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <tr
                    key={u.id}
                    className={`is-clickable${account.id === u.id ? ' is-selected' : ''}`}
                    onClick={() => setAccount(toAccountForm(u))}
                  >
                    <td>
                      <div className="cf-table__name">{u.full_name || '(名称未設定)'}</div>
                      <div className="cf-table__sub">{u.email}</div>
                    </td>
                    <td>
                      <span className="cf-badge cf-badge--navyline">{roleLabel(u.role)}</span>
                    </td>
                    <td style={{ color: 'var(--ink)' }}>{storeSummary(u)}</td>
                    <td style={{ color: 'var(--ink)' }}>{personaSummary(u)}</td>
                    <td>
                      <button
                        type="button"
                        className="cf-iconbtn"
                        aria-label={`${u.email} を削除`}
                        disabled={u.id === currentUser.id}
                        title={
                          u.id === currentUser.id
                            ? 'ログイン中のアカウントは削除できません'
                            : 'このアカウントを削除'
                        }
                        onClick={(e) => {
                          e.stopPropagation()
                          setUserToDelete(u)
                        }}
                      >
                        <TrashIcon />
                      </button>
                    </td>
                  </tr>
                ))}
                {users.length === 0 && (
                  <tr>
                    <td colSpan={5} style={{ color: 'var(--muted)' }}>
                      アカウントがありません。
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
            </div>
          </div>
        </div>
      </div>

      {personaToDelete && (
        <ConfirmDialog
          title="AI人格を削除しますか？"
          message={`「${personaToDelete.name}」を削除します。この人格を使った過去の記事は残ります。`}
          onConfirm={confirmPersonaDelete}
          onCancel={() => setPersonaToDelete(null)}
          busy={busy}
        />
      )}

      {commonToDelete && (
        <ConfirmDialog
          title="共通プロンプトを削除しますか？"
          message="この共通ルールを削除します。この操作は取り消せません。"
          onConfirm={confirmCommonDelete}
          onCancel={() => setCommonToDelete(null)}
          busy={busy}
        />
      )}

      {userToDelete && (
        <ConfirmDialog
          title="アカウントを削除しますか？"
          message={`「${userToDelete.full_name || userToDelete.email}」を削除します。この操作は取り消せません。`}
          onConfirm={confirmUserDelete}
          onCancel={() => setUserToDelete(null)}
          busy={busy}
        />
      )}
    </div>
  )
}
