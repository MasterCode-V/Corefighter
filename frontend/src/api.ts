import { explainWorkflowError } from './lib/format'

const API = '/api/v1'

export type PersonaBrief = {
  id: string
  name: string
}

export type StoreBrief = {
  id: string
  name: string
}

export type User = {
  id: string
  email: string
  full_name: string
  role: string
  store_id: string | null
  store_ids?: string[]
  is_active?: boolean
  created_at?: string
  allowed_personas?: PersonaBrief[]
  allowed_stores?: StoreBrief[]
}

export type Store = {
  id: string
  name: string
  code: string
  sort_order?: number
  is_active?: boolean
  article_config?: Record<string, unknown>
}

export type PurchaseMethod = {
  id: string
  label: string
  sort_order: number
  is_active: boolean
  requires_area: boolean
  linked_store_id: string | null
  created_at?: string
}

export type Persona = {
  id: string
  name: string
  description: string
  tone?: string
  writing_style?: string
  system_prompt?: string
  store_id?: string | null
  is_active?: boolean
  created_at?: string
}

export type PurchaseImage = {
  id: string
  image_type: 'ARTICLE' | 'DETAIL'
  url: string
  filename: string
  sort_order?: number
  product_index?: number | null
}

export type Product = {
  id?: string
  sort_order?: number
  manufacturer?: string | null
  product_name?: string | null
  model_number?: string | null
  category?: string | null
  condition?: string | null
  characteristics?: string | null
  quantity?: number
  quantity_unit?: string
  price?: number | null
}

export type Purchase = {
  id: string
  store_id: string
  persona_id: string | null
  status: string
  purchase_date: string | null
  purchase_method: string | null
  purchase_area: string | null
  quantity: number
  quantity_unit: string
  manufacturer: string | null
  product_name: string | null
  model_number: string | null
  category: string | null
  condition: string | null
  characteristics: string | null
  price: number | null
  manual_notes: string | null
  user_instructions: string | null
  ai_extraction: Record<string, unknown>
  images: PurchaseImage[]
  products: Product[]
}

export type Job = {
  id: string
  job_type: string
  status: string
  error: string | null
  result: Record<string, unknown>
  attempts: number
}

export type ArticleVersion = {
  id: string
  version_no: number
  title: string
  introduction: string
  headings: Array<{ heading?: string; content?: string } | string>
  body: string
  rendered_html: string
  excerpt: string
  category_suggestion: string | null
  tag_suggestions: string[]
  validation_outcome: string | null
  validation_result: Record<string, unknown>
  similarity_score: number | null
}

export type Article = {
  id: string
  purchase_id: string
  store_id?: string
  status: string
  latest_similarity_score: number | null
  wordpress_post_id?: number | null
  published_url?: string | null
  review_note?: string | null
  related_posts?: RelatedPost[]
  current_version: ArticleVersion | null
}

/** Auth only — do not set Content-Type (important for GET/DELETE and bodyless POST). */
function authHeaders(token: string | null): HeadersInit {
  const h: Record<string, string> = {}
  if (token) h.Authorization = `Bearer ${token}`
  return h
}

/** Auth + JSON Content-Type — use only when sending a JSON body. */
function jsonHeaders(token: string | null): HeadersInit {
  return { ...authHeaders(token), 'Content-Type': 'application/json' }
}

async function parse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = body.detail
        ? typeof body.detail === 'string'
          ? body.detail
          : JSON.stringify(body.detail)
        : detail
    } catch {
      /* nginx / proxy HTML error pages have no JSON detail */
    }
    throw new Error(explainWorkflowError(detail, `エラー（HTTP ${res.status}）`))
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export async function login(email: string, password: string) {
  const body = new URLSearchParams({ username: email, password })
  const res = await fetch(`${API}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body,
  })
  return parse<{ access_token: string; refresh_token: string }>(res)
}

export async function me(token: string) {
  const res = await fetch(`${API}/auth/me`, { headers: authHeaders(token) })
  return parse<User>(res)
}

export async function listStores(token: string) {
  const res = await fetch(`${API}/stores`, { headers: authHeaders(token) })
  return parse<Store[]>(res)
}

export async function createStore(
  token: string,
  data: {
    name: string
    code: string
    address?: string
    description?: string
    sort_order?: number
    article_config?: Record<string, unknown>
  },
) {
  const res = await fetch(`${API}/stores`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Store>(res)
}

export async function updateStore(
  token: string,
  id: string,
  data: {
    name?: string
    address?: string
    description?: string
    is_active?: boolean
    sort_order?: number
    article_config?: Record<string, unknown>
  },
) {
  const res = await fetch(`${API}/stores/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Store>(res)
}

export async function listPurchaseMethods(token: string) {
  const res = await fetch(`${API}/purchase-methods`, { headers: authHeaders(token) })
  return parse<PurchaseMethod[]>(res)
}

export async function createPurchaseMethod(
  token: string,
  data: {
    label: string
    sort_order?: number
    is_active?: boolean
    requires_area?: boolean
    linked_store_id?: string | null
  },
) {
  const res = await fetch(`${API}/purchase-methods`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<PurchaseMethod>(res)
}

export async function updatePurchaseMethod(
  token: string,
  id: string,
  data: {
    label?: string
    sort_order?: number
    is_active?: boolean
    requires_area?: boolean
    linked_store_id?: string | null
  },
) {
  const res = await fetch(`${API}/purchase-methods/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<PurchaseMethod>(res)
}

export async function deletePurchaseMethod(token: string, id: string) {
  const res = await fetch(`${API}/purchase-methods/${id}`, {
    method: 'DELETE',
    headers: authHeaders(token),
  })
  if (!res.ok) await parse(res)
}

export async function listPersonas(token: string, includeInactive = false) {
  const q = includeInactive ? '?include_inactive=true' : ''
  const res = await fetch(`${API}/personas${q}`, { headers: authHeaders(token) })
  return parse<Persona[]>(res)
}

export async function createPersona(
  token: string,
  data: { name: string; system_prompt?: string; description?: string; store_id?: string | null },
) {
  const res = await fetch(`${API}/personas`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Persona>(res)
}

export async function updatePersona(
  token: string,
  id: string,
  data: { name?: string; system_prompt?: string; description?: string; is_active?: boolean },
) {
  const res = await fetch(`${API}/personas/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Persona>(res)
}

export async function deletePersona(token: string, id: string) {
  const res = await fetch(`${API}/personas/${id}`, {
    method: 'DELETE',
    headers: authHeaders(token),
  })
  return parse<void>(res)
}

export type ContentRule = {
  id: string
  rule_type: string
  value: string
  note?: string
  store_id?: string | null
  is_active?: boolean
  created_at?: string
}

export async function listContentRules(token: string, ruleType?: string) {
  const qs = ruleType ? `?rule_type=${encodeURIComponent(ruleType)}` : ''
  const res = await fetch(`${API}/content-rules${qs}`, { headers: authHeaders(token) })
  return parse<ContentRule[]>(res)
}

export async function createContentRule(
  token: string,
  data: { rule_type: string; value: string; note?: string; store_id?: string | null },
) {
  const res = await fetch(`${API}/content-rules`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<ContentRule>(res)
}

export async function updateContentRule(
  token: string,
  id: string,
  data: { value?: string; note?: string; is_active?: boolean },
) {
  const res = await fetch(`${API}/content-rules/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<ContentRule>(res)
}

export async function deleteContentRule(token: string, id: string) {
  const res = await fetch(`${API}/content-rules/${id}`, {
    method: 'DELETE',
    headers: authHeaders(token),
  })
  return parse<void>(res)
}

export async function listUsers(token: string) {
  const res = await fetch(`${API}/users`, { headers: authHeaders(token) })
  return parse<User[]>(res)
}

export async function createUser(
  token: string,
  data: {
    email: string
    password: string
    full_name?: string
    role?: string
    store_id?: string | null
    store_ids?: string[]
    allowed_persona_ids?: string[]
  },
) {
  const res = await fetch(`${API}/users`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<User>(res)
}

export async function updateUser(
  token: string,
  id: string,
  data: {
    full_name?: string
    role?: string
    store_id?: string | null
    store_ids?: string[]
    is_active?: boolean
    password?: string
    allowed_persona_ids?: string[]
  },
) {
  const res = await fetch(`${API}/users/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<User>(res)
}

export async function deleteUser(token: string, id: string) {
  const res = await fetch(`${API}/users/${id}`, {
    method: 'DELETE',
    headers: authHeaders(token),
  })
  return parse<void>(res)
}

export async function createPurchase(
  token: string,
  data: {
    store_id: string
    persona_id?: string | null
    purchase_date?: string
    purchase_method?: string
    purchase_area?: string
    quantity?: number
    quantity_unit?: string
    manufacturer?: string
    product_name?: string
    model_number?: string
    category?: string
    condition?: string
    characteristics?: string
    manual_notes?: string
    user_instructions?: string
    products?: Product[]
  },
) {
  const res = await fetch(`${API}/purchases`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Purchase>(res)
}

export async function getPurchase(token: string, id: string) {
  const res = await fetch(`${API}/purchases/${id}`, {
    headers: authHeaders(token),
  })
  return parse<Purchase>(res)
}

export async function updatePurchase(
  token: string,
  id: string,
  data: Record<string, unknown>,
) {
  const res = await fetch(`${API}/purchases/${id}`, {
    method: 'PATCH',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Purchase>(res)
}

export async function uploadImage(
  token: string,
  purchaseId: string,
  file: File,
  imageType: 'ARTICLE' | 'DETAIL',
  sortOrder = 0,
  productIndex?: number,
) {
  // Some browsers send empty / octet-stream types; give the file a sane name+type.
  const safeName = file.name?.includes('.')
    ? file.name
    : `${file.name || 'image'}.jpg`
  const safeFile =
    file.type && file.type !== 'application/octet-stream'
      ? file
      : new File([file], safeName, { type: file.type || 'image/jpeg' })

  // Retry: nginx keep-alive desync occasionally returns a body-less 400
  // right after createPurchase; a fresh connection usually succeeds.
  let lastError: unknown
  for (let attempt = 1; attempt <= 3; attempt++) {
    const form = new FormData()
    form.append('file', safeFile)
    form.append('image_type', imageType)
    form.append('sort_order', String(sortOrder))
    if (productIndex !== undefined) form.append('product_index', String(productIndex))
    try {
      const res = await fetch(`${API}/purchases/${purchaseId}/images`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body: form,
      })
      if (!res.ok && res.status === 400 && attempt < 3) {
        await res.text().catch(() => undefined)
        await new Promise((r) => setTimeout(r, 300 * attempt))
        continue
      }
      return parse<PurchaseImage>(res)
    } catch (err) {
      lastError = err
      if (attempt >= 3) break
      await new Promise((r) => setTimeout(r, 300 * attempt))
    }
  }
  throw lastError instanceof Error ? lastError : new Error('画像のアップロードに失敗しました')
}

export async function deletePurchaseImage(token: string, purchaseId: string, imageId: string) {
  const res = await fetch(`${API}/purchases/${purchaseId}/images/${imageId}`, {
    method: 'DELETE',
    headers: authHeaders(token),
  })
  return parse<void>(res)
}

export async function analyzeImages(token: string, purchaseId: string) {
  let lastError: unknown
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      const res = await fetch(`${API}/purchases/${purchaseId}/analyze`, {
        method: 'POST',
        headers: authHeaders(token),
      })
      if (!res.ok && res.status === 400 && attempt < 3) {
        await res.text().catch(() => undefined)
        await new Promise((r) => setTimeout(r, 250 * attempt))
        continue
      }
      return parse<{ job_id: string; job_type: string; status: string }>(res)
    } catch (err) {
      lastError = err
      if (attempt >= 3) break
      await new Promise((r) => setTimeout(r, 250 * attempt))
    }
  }
  throw lastError instanceof Error
    ? lastError
    : new Error('画像解析の開始に失敗しました')
}

export async function savePurchaseStock(token: string, purchaseId: string) {
  const res = await fetch(`${API}/purchases/${purchaseId}/stock`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<{ article_id: string; purchase_id: string }>(res)
}

export async function generateArticle(
  token: string,
  purchaseId: string,
  userInstructions?: string,
) {
  const res = await fetch(`${API}/purchases/${purchaseId}/generate`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify({
      user_instructions: userInstructions?.trim() ? userInstructions : null,
    }),
  })
  return parse<{ job_id: string; job_type: string; status: string }>(res)
}

export async function getJob(token: string, jobId: string) {
  const res = await fetch(`${API}/jobs/${jobId}`, {
    headers: authHeaders(token),
  })
  return parse<Job>(res)
}

export async function listArticles(token: string) {
  const res = await fetch(`${API}/articles?limit=20`, {
    headers: authHeaders(token),
  })
  return parse<Article[]>(res)
}

export async function getArticle(token: string, id: string) {
  const res = await fetch(`${API}/articles/${id}`, {
    headers: authHeaders(token),
  })
  return parse<Article>(res)
}

export type ArticleEdit = {
  title?: string
  body?: string
  rendered_html?: string
  excerpt?: string
  category_suggestion?: string
  tag_suggestions?: string[]
}

export async function editArticle(token: string, id: string, data: ArticleEdit) {
  const res = await fetch(`${API}/articles/${id}/edit`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Article>(res)
}

export type RelatedPost = {
  id: number | null
  article_id?: string | null
  title: string
  link: string
  date: string
  thumbnail: string | null
  score: number | null
}

export type WordpressTag = {
  id: number
  name: string
  count: number
}

export type ArticleTemplate = {
  label?: string
  area?: string
  thanks_text?: string
  thanks_color?: string
  persona_intro?: string
  phone_general?: string
  phone_dispatch?: string
  line_url?: string
  footer_html?: string
}

export async function getArticleTemplate(token: string, storeId: string) {
  const res = await fetch(`${API}/stores/${storeId}/article-template`, {
    headers: authHeaders(token),
  })
  return parse<{ resolved: Record<string, unknown>; overrides: Record<string, unknown> }>(res)
}

export async function updateArticleTemplate(
  token: string,
  storeId: string,
  data: ArticleTemplate,
) {
  const res = await fetch(`${API}/stores/${storeId}/article-template`, {
    method: 'PATCH',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Store>(res)
}

export async function getRelatedPosts(token: string, articleId: string, limit = 4) {
  const res = await fetch(`${API}/wordpress/${articleId}/related?limit=${limit}`, {
    headers: authHeaders(token),
  })
  return parse<RelatedPost[]>(res)
}

export async function searchRelatedCandidates(
  token: string,
  articleId: string,
  q = '',
  limit = 20,
) {
  const params = new URLSearchParams({ limit: String(limit) })
  if (q.trim()) params.set('q', q.trim())
  const res = await fetch(`${API}/articles/${articleId}/related-candidates?${params}`, {
    headers: authHeaders(token),
  })
  return parse<RelatedPost[]>(res)
}

export async function updateRelatedPosts(token: string, articleId: string, items: RelatedPost[]) {
  const res = await fetch(`${API}/articles/${articleId}/related`, {
    method: 'PUT',
    headers: jsonHeaders(token),
    body: JSON.stringify({
      items: items.slice(0, 4).map((p) => ({
        id: p.id,
        article_id: p.article_id || null,
        title: p.title,
        link: p.link,
        date: p.date,
        thumbnail: p.thumbnail,
        score: p.score,
      })),
    }),
  })
  return parse<Article>(res)
}

export async function listWordpressTags(
  token: string,
  opts: { search?: string; storeId?: string; limit?: number } = {},
) {
  const q = new URLSearchParams()
  if (opts.search) q.set('search', opts.search)
  if (opts.storeId) q.set('store_id', opts.storeId)
  if (opts.limit) q.set('limit', String(opts.limit))
  const qs = q.toString()
  const res = await fetch(`${API}/wordpress/tags${qs ? `?${qs}` : ''}`, {
    headers: authHeaders(token),
  })
  return parse<WordpressTag[]>(res)
}

export async function listArticlesByStatus(token: string, status?: string, limit = 50) {
  const q = status ? `?status=${encodeURIComponent(status)}&limit=${limit}` : `?limit=${limit}`
  const res = await fetch(`${API}/articles${q}`, { headers: authHeaders(token) })
  return parse<Article[]>(res)
}

export async function publishArticle(token: string, articleId: string) {
  const res = await fetch(`${API}/wordpress/${articleId}/publish`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<{ job_id: string; job_type: string; status: string }>(res)
}

export async function listWordpressCategories(token: string, productOnly = true) {
  const q = productOnly ? '?product_only=true' : '?product_only=false'
  const res = await fetch(`${API}/wordpress/categories${q}`, { headers: authHeaders(token) })
  return parse<Array<{ id: number; name: string; is_product: boolean }>>(res)
}

export async function createWordpressDraft(token: string, articleId: string) {
  const res = await fetch(`${API}/wordpress/${articleId}/draft`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<{ job_id: string; job_type: string; status: string }>(res)
}

export async function retryWordpress(
  token: string,
  articleId: string,
  jobType = 'WORDPRESS_PUBLISH',
) {
  const res = await fetch(
    `${API}/wordpress/${articleId}/retry?job_type=${encodeURIComponent(jobType)}`,
    { method: 'POST', headers: authHeaders(token) },
  )
  return parse<{ job_id: string; job_type: string; status: string }>(res)
}

export async function syncWordpressCorpus(token: string) {
  const res = await fetch(`${API}/wordpress/sync`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<{ job_id: string; job_type: string; status: string }>(res)
}

export async function importWordpressArticles(
  token: string,
  options?: { downloadImages?: boolean; syncCorpus?: boolean },
) {
  const q = new URLSearchParams()
  if (options?.downloadImages === false) q.set('download_images', 'false')
  if (options?.syncCorpus) q.set('sync_corpus', 'true')
  const suffix = q.toString() ? `?${q}` : ''
  const res = await fetch(`${API}/wordpress/import-articles${suffix}`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<{ job_id: string; job_type: string; status: string }>(res)
}

export async function regenerateArticle(
  token: string,
  articleId: string,
  instruction?: string,
  options?: { scope?: string; target_section?: string },
) {
  const res = await fetch(`${API}/articles/${articleId}/regenerate`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify({
      scope: options?.scope || 'FULL',
      instruction: instruction || null,
      target_section: options?.target_section || null,
    }),
  })
  return parse<{ job_id: string; job_type: string; status: string }>(res)
}

export type SimilarityResultRow = {
  id: string
  similarity_score: number
  semantic_score: number
  text_score: number
  passed: boolean
  most_similar: Array<{ title?: string; score?: number }>
  repeated_sections: Array<Record<string, unknown>>
  created_at: string
}

export async function listSimilarityResults(token: string, articleId: string) {
  const res = await fetch(`${API}/articles/${articleId}/similarity`, {
    headers: authHeaders(token),
  })
  return parse<SimilarityResultRow[]>(res)
}

export type SimilarityConfig = {
  method: string
  embedding_model: string
  embedding_dimensions: number
  threshold: number
  threshold_note: string
  formula: string
  semantic: Record<string, string>
  text: Record<string, string>
  excluded_from_comparison: string[]
  comparison_scope: string
  high_similarity_paragraphs: string
}

export async function getSimilarityConfig(token: string) {
  const res = await fetch(`${API}/similarity/config`, { headers: authHeaders(token) })
  return parse<SimilarityConfig>(res)
}

export type DashboardSummary = {
  articles_by_status: Record<string, number>
  purchases_by_status: Record<string, number>
  jobs_by_status: Record<string, number>
  published: number
  draft: number
  failed_jobs: number
}

export async function getDashboardSummary(token: string) {
  const res = await fetch(`${API}/dashboard/summary`, { headers: authHeaders(token) })
  return parse<DashboardSummary>(res)
}

export async function getDashboardLogs(token: string, limit = 40) {
  const res = await fetch(`${API}/dashboard/logs?limit=${limit}`, {
    headers: authHeaders(token),
  })
  return parse<
    Array<{
      id: string
      level: string
      category: string
      message: string
      created_at: string
    }>
  >(res)
}

export async function getRecentJobs(token: string, limit = 20) {
  const res = await fetch(`${API}/dashboard/recent-jobs?limit=${limit}`, {
    headers: authHeaders(token),
  })
  return parse<Job[]>(res)
}

export async function listPurchases(token: string, limit = 50) {
  const res = await fetch(`${API}/purchases?limit=${limit}`, { headers: authHeaders(token) })
  return parse<Purchase[]>(res)
}

export async function searchArticles(
  token: string,
  opts: { status?: string; search?: string; storeId?: string; limit?: number } = {},
) {
  const q = new URLSearchParams()
  if (opts.status) q.set('status', opts.status)
  if (opts.search) q.set('search', opts.search)
  if (opts.storeId) q.set('store_id', opts.storeId)
  q.set('limit', String(opts.limit ?? 50))
  const res = await fetch(`${API}/articles?${q}`, { headers: authHeaders(token) })
  return parse<Article[]>(res)
}

export type ArticleListItem = {
  id: string
  purchase_id: string
  store_id: string
  store_name: string
  status: string
  title: string
  thumbnail_url: string | null
  manufacturer: string
  product_name: string
  model_number: string
  product_count: number
  published_url: string | null
  wordpress_post_id: number | null
  created_at: string
  updated_at: string
}

export type ArticleListPage = {
  total: number
  limit: number
  offset: number
  items: ArticleListItem[]
}

export type StoreArticleStats = {
  store_id: string
  store_name: string
  published: number
  draft: number
  total: number
}

export type BrowseParams = {
  status?: string
  storeId?: string
  search?: string
  dateFrom?: string
  dateTo?: string
  order?: string
  limit?: number
  offset?: number
}

export async function browseArticles(token: string, params: BrowseParams = {}) {
  const q = new URLSearchParams()
  if (params.status) q.set('status', params.status)
  if (params.storeId) q.set('store_id', params.storeId)
  if (params.search) q.set('search', params.search)
  if (params.dateFrom) q.set('date_from', params.dateFrom)
  if (params.dateTo) q.set('date_to', params.dateTo)
  q.set('order', params.order || 'updated_desc')
  q.set('limit', String(params.limit ?? 30))
  q.set('offset', String(params.offset ?? 0))
  const res = await fetch(`${API}/articles/browse?${q}`, { headers: authHeaders(token) })
  return parse<ArticleListPage>(res)
}

export async function getArticleStats(token: string) {
  const res = await fetch(`${API}/articles/stats`, { headers: authHeaders(token) })
  return parse<StoreArticleStats[]>(res)
}

export async function deleteArticle(token: string, id: string) {
  const res = await fetch(`${API}/articles/${id}`, {
    method: 'DELETE',
    headers: authHeaders(token),
  })
  return parse<void>(res)
}

export async function triggerSimilarityCheck(token: string, articleId: string) {
  const res = await fetch(`${API}/articles/${articleId}/similarity-check`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<{ job_id: string; job_type: string; status: string }>(res)
}

export async function updateWordpressSite(
  token: string,
  siteId: string,
  data: {
    name?: string
    base_url?: string
    username?: string
    app_password?: string
    default_category_id?: number | null
    default_author_id?: number | null
    is_active?: boolean
  },
) {
  const res = await fetch(`${API}/stores/wordpress/${siteId}`, {
    method: 'PATCH',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Record<string, unknown>>(res)
}

export async function createWordpressSite(
  token: string,
  storeId: string,
  data: {
    name?: string
    base_url: string
    username: string
    app_password: string
    default_category_id?: number | null
    default_author_id?: number | null
  },
) {
  const res = await fetch(`${API}/stores/${storeId}/wordpress`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<Record<string, unknown>>(res)
}

export async function listWordpressSites(token: string, storeId: string) {
  const res = await fetch(`${API}/stores/${storeId}/wordpress`, {
    headers: authHeaders(token),
  })
  return parse<
    Array<{
      id: string
      store_id: string
      name: string
      base_url: string
      username: string
      is_active: boolean
    }>
  >(res)
}

export async function pollJob(
  token: string,
  jobId: string,
  onTick?: (job: Job) => void,
  timeoutMs = 180_000,
): Promise<Job> {
  const start = Date.now()
  while (Date.now() - start < timeoutMs) {
    const job = await getJob(token, jobId)
    onTick?.(job)
    if (['COMPLETED', 'FAILED', 'CANCELLED'].includes(job.status)) return job
    await new Promise((r) => setTimeout(r, 1500))
  }
  throw new Error('処理がタイムアウトしました。時間をおいて再試行してください。')
}

/* ------------------------------------------------------------------ NEWS (Phase 3) */

export type NewsRunCounts = {
  generating: number
  draft: number
  published: number
  failed: number
}

export type NewsRun = {
  id: string
  kind: string
  status: 'QUEUED' | 'RESEARCHING' | 'WRITING' | 'COMPLETED' | 'PARTIAL' | 'FAILED'
  requested_count: number
  store_id: string | null
  params: { note?: string }
  progress: { stage?: string; message?: string }
  error: string | null
  created_at: string
  finished_at: string | null
  counts: NewsRunCounts
}

export type NewsCandidateLog = {
  name: string
  address: string
  outcome: 'adopted' | 'skipped' | 'spare'
  reason: string
  sources: string[]
}

export type NewsArticleBrief = {
  id: string
  run_id: string | null
  kind: string
  status: 'GENERATING' | 'DRAFT' | 'PUBLISHED' | 'FAILED'
  title: string
  store_id: string | null
  property_id: string | null
  image_status: 'UNDECIDED' | 'SELECTED'
  checked_on: string | null
  wordpress_post_id: number | null
  published_url: string | null
  error: string | null
  created_at: string
  updated_at: string
  property_name: string
  thumb_url: string | null
  /** Staff blog: the AI persona that writes it, and how many photos it has. */
  persona_id: string | null
  photo_count: number
}

export type NewsRunDetail = NewsRun & {
  candidates: NewsCandidateLog[]
  articles: NewsArticleBrief[]
  usage: {
    by_model?: Record<string, { input_tokens: number; output_tokens: number; calls: number }>
    web_searches?: number
  }
}

export type NewsSource = {
  url: string
  title: string
  publisher: string
  checked_at: string
  verified: boolean
  matched_on: string
  note: string
  photos?: number
  no_reuse?: boolean
}

export type NewsImageCandidate = {
  id: string
  kind?: 'video'
  permitted?: boolean
  /** The building's photo from the page the text came from (text and image are a set). */
  source_photo?: boolean
  /** That page says 無断転載禁止 or similar: shown, never chosen automatically. */
  no_reuse?: boolean
  /** A general building-site photo (Pixabay / Pexels), not this building. */
  general?: boolean
  /** Shown under the photo when it is not the building itself. */
  caption?: string
  video_id?: string
  published?: string
  url: string
  thumb_url: string
  page_url: string
  title: string
  creator: string
  license: string
  license_url: string
  provider: string
  query: string
  relation: string
}

export type NewsSelectedImage = Omit<Partial<NewsImageCandidate>, 'kind'> & {
  kind: 'candidate' | 'upload' | 'video'
  storage_key?: string
  credit?: string
  /** Attached by the system when the draft was made; staff can change it. */
  auto?: boolean
}

/** One staff photo of a staff-blog draft. */
export type NewsPhoto = {
  id: string
  url: string
  thumb_url: string
  filename: string
  width: number | null
  height: number | null
  /** What the AI saw in it (one line). Empty until the AI has looked at the photo. */
  description: string
  /** Shown in the saved body right now. */
  in_body: boolean
  /** The block that puts this photo into the body. */
  html: string
}

/** Wording in a staff blog that neither the photos nor the staff's note support. */
export type StaffBlogWarning = { phrase: string; reason: string }

/** What a source page says that shows work on the building has begun. */
export type NewsStartProof = { text?: string; url?: string; publisher?: string }

export type NewsArticle = NewsArticleBrief & {
  body_html: string
  excerpt: string
  facts: Record<string, unknown> & {
    unconfirmed?: string[]
    primary_url?: string
    image_search_errors?: string[]
    single_source?: boolean
    completion_unknown?: boolean
    start_unconfirmed?: boolean
    start_proof?: NewsStartProof
    finished_note?: string
    /** Staff blog: what the check found, and what the photos alone do not tell. */
    warnings?: StaffBlogWarning[]
    hints?: string[]
  }
  sources: NewsSource[]
  copy_check: { overlaps?: string[]; sources_compared?: number }
  image_candidates: NewsImageCandidate[]
  selected_image: NewsSelectedImage | null
  published_at: string | null
  preview_html: string
  /** Staff blog only (empty / default for building articles). */
  photos: NewsPhoto[]
  staff_note: string
  closing_line: string
  dial_footer: boolean
  featured_photo: boolean
}

export type StaffBlogSettings = {
  max_photos: number
  max_photo_mb: number
  closing_default: string
  dial_footer: boolean
  featured_photo: boolean
}

export type NewsProperty = {
  id: string
  name: string
  address: string
  municipality: string
  aliases: string[]
  official_url: string
  status: 'STOCK' | 'LATER' | 'REJECTED' | 'RESERVED' | 'USED' | 'RELEASED'
  source: string
  note: string
  post_url: string
  first_article_id: string | null
  created_at: string
  /** What the search found; empty for rows registered by hand or before the stock existed. */
  candidate: {
    building_type?: string
    summary?: string
    completion?: string
    opening?: string
    construction_start?: string
    start_proof?: NewsStartProof
    sources?: NewsSource[]
    photos?: { url: string; page_url: string; publisher?: string; no_reuse?: boolean }[]
  }
  checked_on: string | null
  retry_after: string | null
}

/** The building stock: how many wait, and the search that fills it. */
export type NewsStockSummary = {
  waiting: number
  later: number
  used: number
  rejected: number
  minimum: number
  search: {
    running: boolean
    automatic: boolean
    last_finished_at: string | null
    last_result: {
      added?: number
      later?: number
      rejected?: number
      covered?: number
      known?: number
      rounds?: number
    }
    last_error: string | null
  }
}

/** A site whose owner allowed us to use its photos. */
export type PhotoPermission = {
  id: string
  domain: string
  site_name: string
  credit: string
  terms: string
  granted_by: string
  granted_on: string
  is_active: boolean
}

export async function listPhotoPermissions(token: string) {
  const res = await fetch(`${API}/news/photo-permissions`, { headers: authHeaders(token) })
  return parse<PhotoPermission[]>(res)
}

export async function savePhotoPermission(
  token: string,
  data: { site: string; site_name: string; credit: string; terms: string; granted_by: string; granted_on: string },
) {
  const res = await fetch(`${API}/news/photo-permissions`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<PhotoPermission>(res)
}

export async function revokePhotoPermission(token: string, id: string) {
  const res = await fetch(`${API}/news/photo-permissions/${id}/revoke`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<PhotoPermission>(res)
}

export async function createNewsRun(
  token: string,
  data: { count: number; store_id?: string | null; note?: string },
) {
  const res = await fetch(`${API}/news/runs`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<NewsRun>(res)
}

export async function listNewsRuns(token: string, limit = 20) {
  const res = await fetch(`${API}/news/runs?limit=${limit}`, { headers: authHeaders(token) })
  return parse<NewsRun[]>(res)
}

export async function getNewsRun(token: string, id: string) {
  const res = await fetch(`${API}/news/runs/${id}`, { headers: authHeaders(token) })
  return parse<NewsRunDetail>(res)
}

export async function listNewsArticles(
  token: string,
  params: {
    status?: string
    keyword?: string
    kind?: 'CONSTRUCTION' | 'STAFF_BLOG'
    limit?: number
    offset?: number
  } = {},
) {
  const q = new URLSearchParams()
  if (params.kind) q.set('kind', params.kind)
  if (params.status) q.set('status_filter', params.status)
  if (params.keyword) q.set('keyword', params.keyword)
  q.set('limit', String(params.limit ?? 30))
  q.set('offset', String(params.offset ?? 0))
  const res = await fetch(`${API}/news/articles?${q}`, { headers: authHeaders(token) })
  return parse<{ items: NewsArticleBrief[]; total: number }>(res)
}

export async function getNewsArticle(token: string, id: string) {
  const res = await fetch(`${API}/news/articles/${id}`, { headers: authHeaders(token) })
  return parse<NewsArticle>(res)
}

export async function updateNewsArticle(
  token: string,
  id: string,
  data: {
    title?: string
    body_html?: string
    excerpt?: string
    store_id?: string | null
    clear_store?: boolean
    /** Staff blog only. */
    closing_line?: string
    staff_note?: string
    persona_id?: string
    dial_footer?: boolean
    featured_photo?: boolean
  },
) {
  const res = await fetch(`${API}/news/articles/${id}`, {
    method: 'PUT',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<NewsArticle>(res)
}

export async function selectNewsImage(token: string, id: string, candidateId: string | null) {
  const res = await fetch(`${API}/news/articles/${id}/image`, {
    method: 'PUT',
    headers: jsonHeaders(token),
    body: JSON.stringify({ candidate_id: candidateId }),
  })
  return parse<NewsArticle>(res)
}

export async function researchNewsImages(token: string, id: string) {
  const res = await fetch(`${API}/news/articles/${id}/image-search`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<NewsArticle>(res)
}

export async function uploadNewsImage(token: string, id: string, file: File, credit: string) {
  const form = new FormData()
  form.append('file', file)
  form.append('credit', credit)
  const res = await fetch(`${API}/news/articles/${id}/image-upload`, {
    method: 'POST',
    headers: authHeaders(token),
    body: form,
  })
  return parse<NewsArticle>(res)
}

export async function regenerateNewsArticle(token: string, id: string, instruction: string) {
  const res = await fetch(`${API}/news/articles/${id}/regenerate`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify({ instruction }),
  })
  return parse<{ job_id: string }>(res)
}

export async function sendNewsToWordpress(token: string, id: string, publish: boolean) {
  const res = await fetch(`${API}/news/articles/${id}/wordpress`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify({ publish }),
  })
  return parse<{ job_id: string }>(res)
}

export async function deleteNewsArticle(token: string, id: string) {
  const res = await fetch(`${API}/news/articles/${id}`, {
    method: 'DELETE',
    headers: authHeaders(token),
  })
  return parse<void>(res)
}

/* ---- staff blog (written from staff photos) */

export async function getStaffBlogSettings(token: string) {
  const res = await fetch(`${API}/news/staff-blog/settings`, { headers: authHeaders(token) })
  return parse<StaffBlogSettings>(res)
}

/** An empty draft. Photos are added next, then the AI writes it. */
export async function createStaffBlog(
  token: string,
  data: { persona_id?: string | null; store_id?: string | null; note?: string },
) {
  const res = await fetch(`${API}/news/staff-blog`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<NewsArticle>(res)
}

/** One photo per request (the server's upload limit is per request). */
export async function uploadStaffPhoto(token: string, id: string, file: File) {
  for (let attempt = 1; ; attempt++) {
    const form = new FormData()
    form.append('file', file)
    const res = await fetch(`${API}/news/articles/${id}/photos`, {
      method: 'POST',
      headers: authHeaders(token),
      body: form,
    })
    // Same nginx quirk as uploadImage: an upload right after a JSON request is
    // sometimes answered with a 400 that has no JSON body. Only that answer is
    // sent again; a 400 from the API itself says why and is final.
    if (res.status === 400 && attempt < 3) {
      const answer = await res
        .clone()
        .json()
        .catch(() => null)
      if (!answer?.detail) {
        await new Promise((r) => setTimeout(r, 300 * attempt))
        continue
      }
    }
    return parse<NewsArticle>(res)
  }
}

export async function deleteStaffPhoto(token: string, id: string, photoId: string) {
  const res = await fetch(`${API}/news/articles/${id}/photos/${photoId}`, {
    method: 'DELETE',
    headers: authHeaders(token),
  })
  return parse<NewsArticle>(res)
}

/** The AI looks at the photos and writes (or writes again) the draft. */
export async function generateStaffBlog(
  token: string,
  id: string,
  data: { instruction?: string; persona_id?: string | null; note?: string } = {},
) {
  const res = await fetch(`${API}/news/articles/${id}/staff-blog/generate`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<{ job_id: string }>(res)
}

export async function listNewsProperties(
  token: string,
  params: { keyword?: string; status?: string; limit?: number; offset?: number } = {},
) {
  const q = new URLSearchParams()
  if (params.keyword) q.set('keyword', params.keyword)
  if (params.status) q.set('status_filter', params.status)
  q.set('limit', String(params.limit ?? 50))
  q.set('offset', String(params.offset ?? 0))
  const res = await fetch(`${API}/news/properties?${q}`, { headers: authHeaders(token) })
  return parse<{ items: NewsProperty[]; total: number }>(res)
}

export async function createNewsProperty(
  token: string,
  data: { name: string; address?: string; official_url?: string; note?: string; aliases?: string[] },
) {
  const res = await fetch(`${API}/news/properties`, {
    method: 'POST',
    headers: jsonHeaders(token),
    body: JSON.stringify(data),
  })
  return parse<NewsProperty>(res)
}

export async function setNewsPropertyReleased(token: string, id: string, released: boolean) {
  const res = await fetch(`${API}/news/properties/${id}/${released ? 'release' : 'restore'}`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<NewsProperty>(res)
}

export async function getNewsStock(token: string) {
  const res = await fetch(`${API}/news/stock`, { headers: authHeaders(token) })
  return parse<NewsStockSummary>(res)
}

/** Start a web search that adds buildings to the stock (runs in the background). */
export async function searchNewsStock(token: string) {
  const res = await fetch(`${API}/news/stock/search`, { method: 'POST', headers: authHeaders(token) })
  return parse<{ job_id: string }>(res)
}

/** Take a waiting building out of the stock, or put one back in. */
export async function setNewsPropertyInStock(token: string, id: string, inStock: boolean) {
  const res = await fetch(`${API}/news/properties/${id}/${inStock ? 'stock' : 'exclude'}`, {
    method: 'POST',
    headers: authHeaders(token),
  })
  return parse<NewsProperty>(res)
}
