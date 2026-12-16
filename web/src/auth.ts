import { ref } from 'vue'

const TOKEN_KEY = 'platform.accessToken'
const ID_TOKEN_KEY = 'platform.idToken'
const OIDC_LOGIN_KEY = 'platform.oidcLogin'
const VERIFIER_KEY = 'platform.pkceVerifier'
const STATE_KEY = 'platform.oauthState'

const authRevision = ref(0)

function markAuthChanged(): void {
  authRevision.value += 1
}

const authority = (import.meta.env.VITE_OIDC_AUTHORITY ?? '').replace(/\/+$/, '')
const clientId = import.meta.env.VITE_OIDC_CLIENT_ID ?? ''
const audience = import.meta.env.VITE_OIDC_AUDIENCE ?? ''
const scopes = import.meta.env.VITE_OIDC_SCOPE || 'openid profile email'
const redirectUri =
  import.meta.env.VITE_OIDC_REDIRECT_URI || `${window.location.origin}/oidc/callback`

export function isOidcConfigured(): boolean {
  return Boolean(authority && clientId)
}

function requireConfig(): void {
  if (!isOidcConfigured()) {
    throw new Error('未配置 VITE_OIDC_AUTHORITY 或 VITE_OIDC_CLIENT_ID')
  }
}

function randomValue(length = 32): string {
  const bytes = new Uint8Array(length)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
}

function base64Url(value: string): string {
  return btoa(value).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

async function pkceChallenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))
  return base64Url(String.fromCharCode(...new Uint8Array(digest)))
}

export function getAccessToken(): string | null {
  return sessionStorage.getItem(TOKEN_KEY)
}

export function isAuthenticated(): boolean {
  void authRevision.value
  return Boolean(getAccessToken())
}

export async function loginWithPassword(username: string, password: string): Promise<void> {
  const response = await fetch('/api/v1/auth/password', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? `登录失败: ${response.status}`)
  }
  const payload = (await response.json()) as { access_token?: string }
  if (!payload.access_token) throw new Error('登录响应缺少 access_token')
  sessionStorage.setItem(TOKEN_KEY, payload.access_token)
  sessionStorage.removeItem(ID_TOKEN_KEY)
  sessionStorage.removeItem(OIDC_LOGIN_KEY)
  sessionStorage.removeItem(STATE_KEY)
  sessionStorage.removeItem(VERIFIER_KEY)
  markAuthChanged()
}

export async function loginWithOidc(): Promise<void> {
  requireConfig()
  const verifier = randomValue()
  const state = randomValue()
  sessionStorage.setItem(VERIFIER_KEY, verifier)
  sessionStorage.setItem(STATE_KEY, state)
  const challenge = await pkceChallenge(verifier)
  const params = new URLSearchParams({
    response_type: 'code',
    client_id: clientId,
    redirect_uri: redirectUri,
    scope: scopes,
    state,
    code_challenge: challenge,
    code_challenge_method: 'S256',
  })
  if (audience) params.set('audience', audience)
  const authorizeUrl = import.meta.env.VITE_OIDC_AUTHORIZE_URL || `${authority}/authorize`
  window.location.assign(`${authorizeUrl}?${params.toString()}`)
}

export async function handleOidcCallback(): Promise<boolean> {
  requireConfig()
  const params = new URLSearchParams(window.location.search)
  const oidcError = params.get('error')
  if (oidcError) {
    const description = params.get('error_description')
    sessionStorage.removeItem(STATE_KEY)
    sessionStorage.removeItem(VERIFIER_KEY)
    throw new Error(`OIDC 授权失败: ${description || oidcError}`)
  }
  const code = params.get('code')
  const state = params.get('state')
  const expectedState = sessionStorage.getItem(STATE_KEY)
  const verifier = sessionStorage.getItem(VERIFIER_KEY)
  if (!code || !state || !expectedState || state !== expectedState || !verifier) {
    throw new Error('OIDC 回调参数无效')
  }

  const body = new URLSearchParams({
    grant_type: 'authorization_code',
    code,
    client_id: clientId,
    redirect_uri: redirectUri,
    code_verifier: verifier,
  })
  const tokenUrl = import.meta.env.VITE_OIDC_TOKEN_URL || `${authority}/oauth/token`
  const response = await fetch(tokenUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body,
  })
  if (!response.ok) throw new Error(`OIDC token 交换失败: ${response.status}`)
  const payload = (await response.json()) as {
    access_token?: string
    id_token?: string
  }
  if (!payload.access_token) throw new Error('OIDC 响应缺少 access_token')

  sessionStorage.setItem(TOKEN_KEY, payload.access_token)
  if (payload.id_token) {
    sessionStorage.setItem(ID_TOKEN_KEY, payload.id_token)
  } else {
    sessionStorage.removeItem(ID_TOKEN_KEY)
  }
  sessionStorage.setItem(OIDC_LOGIN_KEY, '1')
  sessionStorage.removeItem(STATE_KEY)
  sessionStorage.removeItem(VERIFIER_KEY)
  markAuthChanged()
  return true
}

export function buildOidcLogoutUrl(): string | null {
  if (!isOidcConfigured() || sessionStorage.getItem(OIDC_LOGIN_KEY) !== '1') {
    return null
  }
  const params = new URLSearchParams()
  const idToken = sessionStorage.getItem(ID_TOKEN_KEY)
  if (idToken) params.set('id_token_hint', idToken)
  params.set('post_logout_redirect_uri', `${window.location.origin}/login`)
  params.set('state', randomValue(16))
  return `${authority}/end_session?${params.toString()}`
}

export function logout(): void {
  sessionStorage.removeItem(TOKEN_KEY)
  sessionStorage.removeItem(ID_TOKEN_KEY)
  sessionStorage.removeItem(OIDC_LOGIN_KEY)
  sessionStorage.removeItem(STATE_KEY)
  sessionStorage.removeItem(VERIFIER_KEY)
  markAuthChanged()
}
