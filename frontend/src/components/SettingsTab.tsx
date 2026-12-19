import { useState, useEffect, useCallback } from 'react'
import ApiKeyDialog from './ApiKeyDialog'
import BackendDirDialog from './BackendDirDialog'
import ModelProfileDialog from './ModelProfileDialog'
import T2IModelProfileDialog from './T2IModelProfileDialog'
import CivitaiDialog from './CivitaiDialog'
import HuggingFaceDialog from './HuggingFaceDialog'
import CompatibleBackendDialog from './CompatibleBackendDialog'
import Toggle from './Toggle'
import { useT, useLanguage, toLang } from '../i18n'

type BackendInfo = {
  backends: string[]
  labels: Record<string, string>
  default: string
}

type Props = {
  llmBackend: string
  onLlmBackendChange: (b: string) => void
  t2iBackend: string
  onT2iBackendChange: (b: string) => void
  ttsBackend: string
  onTtsBackendChange: (b: string) => void
  candidateCount: number
  onCandidateCountChange: (n: number) => void
  theme: 'dark' | 'light'
  onThemeToggle: () => void
}

const LANG_OPTIONS = [
  { value: 'ja', label: '日本語' },
  { value: 'en', label: 'English' },
  { value: 'zh', label: '中文' },
  { value: 'ko', label: '한국어' },
  { value: 'es', label: 'Español' },
  { value: 'fr', label: 'Français' },
  { value: 'de', label: 'Deutsch' },
]

const C2_OPTION_VALUES = ['none', 'argos', 'library', 'deepl', 'llm']
const T2I_TRIGGER_VALUES = ['end', 'start', 'manual', 'interval']
const T2I_FORMAT_VALUES = ['danbooru', 'natural', 'e621', 'other']
const T2I_PROMPT_MODE_VALUES = ['current', 'passthrough', 'dedicated']

const SIZE_PRESETS = [
  { label: '512×512',   w: 512,  h: 512 },
  { label: '512×768',   w: 512,  h: 768 },
  { label: '768×512',   w: 768,  h: 512 },
  { label: '768×1024',  w: 768,  h: 1024 },
  { label: '850×400',   w: 850,  h: 400 },
  { label: '1024×576',  w: 1024, h: 576 },
  { label: '1216×832',  w: 1216, h: 832 },
  { label: '832×1216',  w: 832,  h: 1216 },
  { label: '1344×768',  w: 1344, h: 768 },
  { label: '768×1344',  w: 768,  h: 1344 },
  { label: '1024×1024', w: 1024, h: 1024 },
]

function sizeLabel(w: number, h: number) {
  const p = SIZE_PRESETS.find(p => p.w === w && p.h === h)
  return p ? p.label : `${w}×${h}`
}

function llmModelKey(backend: string): string {
  return backend === 'textgen_webui' ? 'tgw_autoload_model' : `llm_ext_model_${backend}`
}

function t2iModelKey(backend: string): string {
  return `t2i_model_${backend}`
}


export default function SettingsTab({
  llmBackend, onLlmBackendChange,
  t2iBackend, onT2iBackendChange,
  ttsBackend, onTtsBackendChange,
  candidateCount, onCandidateCountChange,
  theme, onThemeToggle,
}: Props) {
  const t = useT()
  const { setLang } = useLanguage()
  const [llmBackends, setLlmBackends] = useState<BackendInfo | null>(null)
  const [ttsBackends, setTtsBackends] = useState<BackendInfo | null>(null)
  const [t2iBackends, setT2iBackends] = useState<BackendInfo | null>(null)
  const [llmModels, setLlmModels] = useState<string[]>([])
  // サーバーが未保存時に使う既定モデル。画面の初期表示もこれに揃える（一覧の先頭ではなく）
  const [llmDefaultModel, setLlmDefaultModel] = useState('')
  const [t2iModels, setT2iModels] = useState<string[]>([])
  const [t2iWorkflows, setT2iWorkflows] = useState<string[]>([])
  const [civitaiModels, setCivitaiModels] = useState<{label: string; model_air: string}[]>([])
  const [showApiKeyDialog, setShowApiKeyDialog] = useState(false)
  const [showBackendDirDialog, setShowBackendDirDialog] = useState(false)
  const [cloudflaredDir, setCloudflaredDir] = useState('')
  const [cloudflaredDirSaving, setCloudflaredDirSaving] = useState(false)
  const [cloudflaredDirMsg, setCloudflaredDirMsg] = useState('')
  const [cloudflaredDirBrowsing, setCloudflaredDirBrowsing] = useState(false)
  const [showModelProfile, setShowModelProfile] = useState(false)
  const [compatibleBackends, setCompatibleBackends] = useState<{name: string; label: string; base_url: string; model: string; extra_headers: Record<string,string>; capabilities: string[]; has_key: boolean}[]>([])
  const [showCompatibleDialog, setShowCompatibleDialog] = useState(false)
  const [editingBackend, setEditingBackend] = useState<typeof compatibleBackends[0] | null>(null)
  const [showT2iProfile, setShowT2iProfile] = useState(false)
  const [showCivitai, setShowCivitai] = useState(false)
  const [showHf, setShowHf] = useState(false)
  const [appSettings, setAppSettings] = useState<Record<string, unknown>>({})
  const [appVersion, setAppVersion] = useState('')
  const [llmLaunchMsg, setLlmLaunchMsg] = useState('')
  const [ttsLaunchMsg, setTtsLaunchMsg] = useState('')
  const [t2iLaunchMsg, setT2iLaunchMsg] = useState('')
  const [llmDebug, setLlmDebug] = useState(false)
  const [ttsDebug, setTtsDebug] = useState(false)
  const [t2iDebug, setT2iDebug] = useState(false)
  const [jwtRegenerating, setJwtRegenerating] = useState(false)
  const [jwtRegenerateMsg, setJwtRegenerateMsg] = useState('')

  useEffect(() => {
    fetch('/api/settings/version')
      .then(r => r.json())
      .then(data => setAppVersion(data.version || ''))
      .catch(() => {})
    fetch('/api/settings/backends')
      .then(r => r.json())
      .then(data => {
        if (data.llm) setLlmBackends(data.llm)
        if (data.tts) setTtsBackends(data.tts)
        if (data.t2i) setT2iBackends(data.t2i)
      })
    fetch('/api/settings/')
      .then(r => r.json())
      .then(data => setAppSettings(data.settings || {}))
    fetchCompatibleBackends()
  }, [])

  const fetchCompatibleBackends = () => {
    fetch('/api/settings/compatible-backends')
      .then(r => r.json())
      .then(data => setCompatibleBackends(data.backends || []))
      .catch(() => {})
  }

  const t2iMKey = t2iModelKey(t2iBackend)

  const fetchLlmModels = useCallback((backend: string) => {
    if (!backend) return
    setLlmModels([])
    setLlmDefaultModel('')
    fetch(`/api/settings/llm-models?backend=${encodeURIComponent(backend)}`)
      .then(r => r.json())
      .then(data => {
        setLlmModels(data.models || [])
        setLlmDefaultModel(data.default || '')
      })
      .catch(() => {})
  }, [])

  useEffect(() => {
    fetchLlmModels(llmBackend)
  }, [llmBackend])

  useEffect(() => {
    if (t2iBackend !== 'civitai') return
    fetch('/api/settings/civitai-models')
      .then(r => r.json())
      .then(data => setCivitaiModels(data.models || []))
  }, [t2iBackend, showCivitai])

  useEffect(() => {
    if (!t2iBackend) return
    setT2iModels([])
    setT2iWorkflows([])
    fetch(`/api/settings/t2i-models?backend=${encodeURIComponent(t2iBackend)}`)
      .then(r => r.json())
      .then(data => {
        setT2iModels(data.models || [])
        setT2iWorkflows(data.workflows || [])
      })
      .catch(() => {})
  }, [t2iBackend])

  useEffect(() => {
    fetch('/api/settings/cloudflared-dir')
      .then(r => r.json())
      .then(data => setCloudflaredDir(data.dir || ''))
      .catch(() => {})
  }, [])

  const saveCloudflaredDir = async () => {
    setCloudflaredDirSaving(true)
    try {
      await fetch('/api/settings/cloudflared-dir', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dir: cloudflaredDir }),
      })
      setCloudflaredDirMsg(t('settings.msg.cloudflaredDirSaved'))
      setTimeout(() => setCloudflaredDirMsg(''), 2000)
    } finally {
      setCloudflaredDirSaving(false)
    }
  }

  const browseCloudflaredDir = async () => {
    setCloudflaredDirBrowsing(true)
    try {
      const res = await fetch('/api/settings/browse-dir')
      const data = await res.json()
      if (data.path) setCloudflaredDir(data.path)
    } finally {
      setCloudflaredDirBrowsing(false)
    }
  }

  const get = useCallback(<T,>(key: string, def: T): T => {
    return (key in appSettings ? appSettings[key] : def) as T
  }, [appSettings])

  const LOCAL_BACKENDS: Record<string, string[]> = {
    llm: ['textgen_webui', 'ollama', 'llamacpp'],
    tts: ['voicevox', 'kokoro', 'irodori'],
    t2i: ['a1111', 'comfyui'],
  }

  const stopBackend = (id: string) => {
    if (!id) return
    fetch(`/api/settings/stop-backend?id=${id}`).catch(() => {})
  }

  const launchBackend = async (id: string, setMsg: (m: string) => void, afterLaunch?: () => void) => {
    setMsg(t('settings.launch.checking'))
    try {
      const res = await fetch(`/api/settings/launch-backend?id=${id}`)
      const data = await res.json()
      if (data.status === 'already_running') { setMsg(t('settings.launch.running')); afterLaunch?.() }
      else if (data.status === 'launched') { setMsg(t('settings.launch.launched')); afterLaunch?.() }
      else if (data.status === 'error') setMsg(`✗ ${data.message || 'error'}`)
      else setMsg('')
    } catch { setMsg(t('settings.launch.connectionError')) }
    setTimeout(() => setMsg(''), 5000)
  }

  const set = useCallback(async (key: string, value: unknown) => {
    setAppSettings(prev => ({ ...prev, [key]: value }))
    fetch('/api/settings/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ settings: { [key]: value } }),
    })
    window.dispatchEvent(new CustomEvent('def-settings-change', { detail: { key, value } }))
  }, [])

  const setSize = (widthKey: string, heightKey: string, w: number, h: number) => {
    setAppSettings(prev => ({ ...prev, [widthKey]: w, [heightKey]: h }))
    fetch('/api/settings/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ settings: { [widthKey]: w, [heightKey]: h } }),
    }).catch(e => console.error('setSize save error:', e))
    window.dispatchEvent(new CustomEvent('def-settings-change', { detail: { key: widthKey, value: w } }))
    window.dispatchEvent(new CustomEvent('def-settings-change', { detail: { key: heightKey, value: h } }))
  }

  const modelKey = llmModelKey(llmBackend)
  const llmModelFallback = llmModels.includes(llmDefaultModel) ? llmDefaultModel : (llmModels[0] ?? '')
  // llama.cpp はモデルを選ぶとサーバーを起動し直す。まだ選んでいなければ空の欄を出す（先頭のモデルを選んだ
  // ように見せない。並びの先頭は大きな BF16 のこともある）
  const llmNeedsPick = llmBackend === 'llamacpp' && !get(modelKey, '')

  return (
    <div className="tab-content settings-tab">
      <h2>{t('settings.heading')}</h2>

      {/* ── LLM Backend ── */}
      <div className="settings-section">
        <h3>
          {t('settings.section.llm')}
          <label className="debug-mode-label">
            <input type="checkbox" checked={llmDebug} onChange={e => setLlmDebug(e.target.checked)} />
            {t('settings.label.multiLaunch')}
          </label>
        </h3>
        {llmBackends && (
          <select value={llmBackend} onChange={async e => {
            const b = e.target.value
            if (!llmDebug && LOCAL_BACKENDS.llm.includes(llmBackend) && llmBackend !== b) stopBackend(llmBackend)
            onLlmBackendChange(b)
            if (LOCAL_BACKENDS.llm.includes(b)) launchBackend(b, setLlmLaunchMsg, () => fetchLlmModels(b))
            else setLlmLaunchMsg('')
          }}>
            {llmBackends.backends.map(b => (
              <option key={b} value={b}>{llmBackends.labels[b] || b}</option>
            ))}
          </select>
        )}
        {llmLaunchMsg && <div className="tts-launch-msg">{llmLaunchMsg}</div>}
        <div className="settings-row" style={{ marginTop: 8 }}>
          <label>{t('settings.label.model')}</label>
          <div style={{ display: 'flex', gap: 6, flex: 1 }}>
            {llmModels.length > 0 ? (
              <select
                style={{ flex: 1 }}
                value={llmNeedsPick ? '' : get(modelKey, llmModelFallback)}
                onChange={e => {
                  const m = e.target.value
                  set(modelKey, m)
                  if ((llmBackend === 'textgen_webui' || llmBackend === 'llamacpp') && m) {
                    setLlmLaunchMsg(t('settings.launch.modelLoading'))
                    fetch(`/api/settings/load-llm-model?backend=${llmBackend}&model=${encodeURIComponent(m)}`)
                      .then(r => r.json())
                      .then(data => {
                        if (data.status === 'ok') setLlmLaunchMsg(t('settings.launch.modelLoaded'))
                        else setLlmLaunchMsg(`⚠ ${data.message || data.status}`)
                      })
                      .catch(e => setLlmLaunchMsg(`⚠ ${e}`))
                  }
                }}
              >
                {llmNeedsPick && <option value="">{t('settings.label.modelPick')}</option>}
                {llmModels.map(m => <option key={m} value={m}>{m}</option>)}
              </select>
            ) : (
              <span style={{ flex: 1, fontSize: '0.82em', color: '#888', alignSelf: 'center' }}>
                {t('settings.label.modelPending')}
              </span>
            )}
            <button className="turn-btn" onClick={() => {
              fetchLlmModels(llmBackend)
              if (llmBackend === 'textgen_webui') {
                const currentModel = get(modelKey, '')
                if (currentModel) {
                  setLlmLaunchMsg(t('settings.launch.modelLoading'))
                  fetch(`/api/settings/load-llm-model?backend=textgen_webui&model=${encodeURIComponent(currentModel)}`)
                    .then(r => r.json())
                    .then(data => {
                      if (data.status === 'ok') setLlmLaunchMsg(t('settings.launch.modelLoaded'))
                      else setLlmLaunchMsg(`⚠ ${data.message || data.status}`)
                    })
                    .catch(e => setLlmLaunchMsg(`⚠ ${e}`))
                }
              }
            }} title={t('settings.label.modelRefresh.title')}>🔄</button>
          </div>
        </div>
        {get(modelKey, llmModelFallback) && (
          <button className="profile-open-btn" style={{ marginTop: 8 }} onClick={() => setShowModelProfile(true)}>
            {t('settings.label.modelProfileBtn')}
          </button>
        )}
      </div>

      <div className="settings-section">
        <h3>
          {t('settings.section.tts')}
          <label className="debug-mode-label">
            <input type="checkbox" checked={ttsDebug} onChange={e => setTtsDebug(e.target.checked)} />
            {t('settings.label.multiLaunch')}
          </label>
        </h3>
        <select value={ttsBackend} onChange={async e => {
          const b = e.target.value
          if (!ttsDebug && LOCAL_BACKENDS.tts.includes(ttsBackend) && ttsBackend !== b) stopBackend(ttsBackend)
          onTtsBackendChange(b)
          if (LOCAL_BACKENDS.tts.includes(b)) launchBackend(b, setTtsLaunchMsg)
          else setTtsLaunchMsg('')
        }}>
          {ttsBackends
            ? ttsBackends.backends.map(b => (
                <option key={b} value={b}>{ttsBackends.labels[b] || b}</option>
              ))
            : <>
                <option value="voicevox">{t('settings.tts.voicevox')}</option>
                <option value="kokoro">{t('settings.tts.kokoro')}</option>
                <option value="irodori">{t('settings.tts.irodori')}</option>
                <option value="gemini_tts">Gemini TTS API</option>
                <option value="openai_tts">OpenAI TTS API</option>
              </>
          }
        </select>
        {ttsLaunchMsg && <div className="tts-launch-msg">{ttsLaunchMsg}</div>}
        {ttsBackend === 'voicevox' && (
          <div className="settings-row" style={{ marginTop: 6 }}>
            <label>{t('settings.label.voicevoxCpuMode')}</label>
            <input
              type="checkbox"
              checked={!!get('tts_voicevox_cpu_mode', false)}
              onChange={async e => {
                const v = e.target.checked
                await set('tts_voicevox_cpu_mode', v)
                stopBackend('voicevox')
                setTimeout(() => launchBackend('voicevox', setTtsLaunchMsg), 1200)
              }}
            />
          </div>
        )}
      </div>

      {/* ── T2I Backend ── */}
      <div className="settings-section">
        <h3>
          {t('settings.section.t2i')}
          <label className="debug-mode-label">
            <input type="checkbox" checked={t2iDebug} onChange={e => setT2iDebug(e.target.checked)} />
            {t('settings.label.multiLaunch')}
          </label>
        </h3>
        {t2iBackends && (
          <select value={t2iBackend} onChange={async e => {
            const b = e.target.value
            if (!t2iDebug && LOCAL_BACKENDS.t2i.includes(t2iBackend) && t2iBackend !== b) stopBackend(t2iBackend)
            onT2iBackendChange(b)
            if (LOCAL_BACKENDS.t2i.includes(b)) launchBackend(b, setT2iLaunchMsg)
            else setT2iLaunchMsg('')
          }}>
            {t2iBackends.backends.map(b => (
              <option key={b} value={b}>{t2iBackends.labels[b] || b}</option>
            ))}
          </select>
        )}
        {t2iLaunchMsg && <div className="tts-launch-msg">{t2iLaunchMsg}</div>}
        {t2iModels.length > 0 && (
          <div className="settings-row" style={{ marginTop: 8 }}>
            <label>{t('settings.label.model')}</label>
            <select
              value={get(t2iMKey, t2iModels[0])}
              onChange={e => set(t2iMKey, e.target.value)}
            >
              {t2iModels.map(m => <option key={m} value={m}>{m}</option>)}
            </select>
          </div>
        )}
        {t2iWorkflows.length > 0 && (
          <div className="settings-row" style={{ marginTop: 8 }}>
            <label>{t('settings.label.workflow')}</label>
            <select
              value={get('comfyui_workflow', t2iWorkflows[0])}
              onChange={e => set('comfyui_workflow', e.target.value)}
            >
              {t2iWorkflows.map(w => <option key={w} value={w}>{w}</option>)}
            </select>
          </div>
        )}
        {t2iBackend === 'civitai' && civitaiModels.length > 0 && (
          <div className="settings-row" style={{ marginTop: 8 }}>
            <label>{t('settings.label.model')}</label>
            <select
              value={get(t2iMKey, civitaiModels[0]?.model_air ?? '') as string}
              onChange={e => set(t2iMKey, e.target.value)}
            >
              {civitaiModels.map(m => (
                <option key={m.model_air} value={m.model_air}>
                  {m.label !== m.model_air ? m.label : m.model_air}
                </option>
              ))}
            </select>
          </div>
        )}
        {t2iBackend === 'civitai' && (
          <button className="profile-open-btn" style={{ marginTop: 8 }} onClick={() => setShowCivitai(true)}>
            {t('settings.label.civitaiBtn')}
          </button>
        )}
        {t2iBackend === 'huggingface' && (
          <>
            {get(t2iMKey, '') && (
              <div className="settings-row" style={{ marginTop: 4 }}>
                <label>{t('settings.label.hfSelected')}</label>
                <span style={{ fontSize: '0.82em', fontFamily: 'monospace', color: '#a8d8f0' }}>
                  {get(t2iMKey, '') as string}
                </span>
              </div>
            )}
            <button className="profile-open-btn" style={{ marginTop: 8 }} onClick={() => setShowHf(true)}>
              {t('settings.label.hfBtn')}
            </button>
          </>
        )}
        {t2iBackend === 'openai' && (
          <div className="settings-row" style={{ marginTop: 8 }}>
            <label>{t('settings.label.model')}</label>
            <input
              type="text"
              placeholder="gpt-image-1"
              value={get(t2iMKey, '') as string}
              onChange={e => set(t2iMKey, e.target.value)}
              style={{ border: '1px solid #444', borderRadius: 4, padding: '9px 8px', fontSize: '1em', flex: 1, fontFamily: 'monospace' }}
            />
          </div>
        )}
        {get(t2iMKey, '') && (
          <button className="profile-open-btn" style={{ marginTop: 8 }} onClick={() => setShowT2iProfile(true)}>
            {t('settings.label.modelProfileBtn')}
          </button>
        )}
      </div>

      <div className="settings-section">
        <h3>{t('settings.section.backendApi')}</h3>
        <div className="settings-btn-row">
          <button className="api-key-open-btn" onClick={() => setShowBackendDirDialog(true)}>
            {t('settings.label.backendDirBtn')}
          </button>
          <button className="api-key-open-btn" onClick={() => setShowApiKeyDialog(true)}>
            {t('settings.label.apiKeyBtn')}
          </button>
        </div>
      </div>

      <div className="settings-divider" />

      {/* ── OpenAI互換バックエンド ── */}
      <div className="settings-section">
        <h3>{t('settings.section.compatibleBackends')}</h3>
        {compatibleBackends.length > 0 && (
          <div style={{ maxHeight: 200, overflowY: 'auto', marginBottom: 8 }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
            <thead>
              <tr style={{ textAlign: 'left', opacity: 0.6 }}>
                <th style={{ padding: '2px 6px' }}>{t('settings.compatibleBackends.nameCol')}</th>
                <th style={{ padding: '2px 6px' }}>Base URL</th>
                <th style={{ padding: '2px 6px' }}>{t('compatibleBackend.capabilitiesTitle')}</th>
                <th style={{ padding: '2px 6px' }}>Key</th>
                <th style={{ padding: '2px 6px' }} />
              </tr>
            </thead>
            <tbody>
              {compatibleBackends.map(b => (
                <tr key={b.name}>
                  <td style={{ padding: '2px 6px' }}>{b.label || b.name}</td>
                  <td style={{ padding: '2px 6px', opacity: 0.7, fontSize: 11 }}>{b.base_url}</td>
                  <td style={{ padding: '2px 6px' }}>{b.capabilities.join(', ')}</td>
                  <td style={{ padding: '2px 6px' }}>{b.has_key ? '✓' : '—'}</td>
                  <td style={{ padding: '2px 6px' }}>
                    <button style={{ marginRight: 4 }} onClick={() => { setEditingBackend(b); setShowCompatibleDialog(true) }}>{t('settings.compatibleBackends.editBtn')}</button>
                    <button onClick={async () => {
                      await fetch(`/api/settings/compatible-backends/${b.name}`, { method: 'DELETE' })
                      fetchCompatibleBackends()
                    }}>{t('dialog.deleteBtn')}</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        )}
        <button className="api-key-open-btn" onClick={() => { setEditingBackend(null); setShowCompatibleDialog(true) }}>
          {t('settings.compatibleBackends.addBtn')}
        </button>
      </div>

      <div className="settings-divider" />

      {/* ── T2I Settings ── */}
      <div className="settings-section">
        <h3>{t('settings.section.t2iSettings')}</h3>
        <div className="settings-row">
          <label>{t('settings.label.t2iTrigger')}</label>
          <select value={get('t2i_trigger_mode', 'end')} onChange={e => set('t2i_trigger_mode', e.target.value)}>
            {T2I_TRIGGER_VALUES.map(v => <option key={v} value={v}>{t(`settings.t2iTrigger.${v}`)}</option>)}
          </select>
        </div>
        <div className="settings-row">
          <label>{t('settings.label.promptFormat')}</label>
          <select value={get('t2i_prompt_format', 'danbooru')} onChange={e => set('t2i_prompt_format', e.target.value)}>
            {T2I_FORMAT_VALUES.map(v => <option key={v} value={v}>{t(`settings.t2iFormat.${v}`)}</option>)}
          </select>
        </div>
        <div className="settings-row">
          <label>{t('settings.label.emotionTagAuto')}</label>
          <Toggle checked={get('emotion_tag_enabled', true)} onChange={v => set('emotion_tag_enabled', v)} />
        </div>
        <div className="settings-row">
          <label>{t('settings.label.translationMethod')}</label>
          <select value={get('c2_method', 'none')} onChange={e => set('c2_method', e.target.value)}>
            {C2_OPTION_VALUES.map(v => (
              <option key={v} value={v}>{v === 'deepl' ? 'DeepL API' : t(`settings.c2.${v}`)}</option>
            ))}
          </select>
        </div>
      </div>

      <div className="settings-divider" />

      {/* ── Chat Settings ── */}
      <div className="settings-section">
        <h3>{t('settings.section.chat')}</h3>
        <div className="settings-row">
          <label>{t('settings.label.charGreeting')}</label>
          <Toggle checked={get('character_greeting', true)} onChange={v => set('character_greeting', v)} />
        </div>
        <div className="settings-row">
          <label>{t('settings.label.undoCount')}</label>
          <input
            type="number" min={1} max={10}
            className="settings-number"
            value={get('undo_max_history', 5)}
            onChange={e => set('undo_max_history', Number(e.target.value))}
          />
        </div>
        <div className="settings-row">
          <label>{t('settings.label.chatIllustSize')}</label>
          <select
            value={sizeLabel(get('t2i_width', 512), get('t2i_height', 768))}
            onChange={e => {
              const p = SIZE_PRESETS.find(p => p.label === e.target.value)
              if (p) setSize('t2i_width', 't2i_height', p.w, p.h)
            }}
          >
            {SIZE_PRESETS.map(p => <option key={p.label} value={p.label}>{p.label}</option>)}
          </select>
        </div>
      </div>

      <div className="settings-divider" />

      {/* ── Session Settings ── */}
      <div className="settings-section">
        <h3>{t('settings.section.session')}</h3>
        <div className="settings-row">
          <label>{t('settings.label.actionsPerTurn')}</label>
          <div className="count-buttons">
            {[1,2,3,4,5].map(n => (
              <button key={n} className={`count-btn ${get('session_actions_per_turn', 2) === n ? 'active' : ''}`}
                onClick={() => set('session_actions_per_turn', n)}>{n}</button>
            ))}
          </div>
        </div>
        <div className="settings-row">
          <label>{t('settings.label.repeatPenalty')}</label>
          <input
            type="number" min={0} max={10}
            className="settings-number"
            value={get('session_repeat_penalty_count', 2)}
            onChange={e => set('session_repeat_penalty_count', Number(e.target.value))}
          />
        </div>
        <div className="settings-row">
          <label>{t('settings.label.maxCounter')}</label>
          <input
            type="number" min={1} max={20}
            className="settings-number"
            value={get('session_max_counter', 5)}
            onChange={e => set('session_max_counter', Number(e.target.value))}
          />
        </div>
        <div className="settings-row">
          <label>{t('settings.label.disconnectTimeoutSec')}</label>
          <input
            type="number" min={10} max={600}
            className="settings-number"
            value={get('disconnect_timeout_sec', 60)}
            onChange={e => set('disconnect_timeout_sec', Number(e.target.value))}
          />
        </div>
        <div className="settings-row">
          <label title={t('settings.label.dailyGenerationLimit.title')}>{t('settings.label.dailyGenerationLimit')}</label>
          <input
            type="number" min={0} max={10000}
            className="settings-number"
            value={get('session_daily_generation_limit', 0)}
            onChange={e => set('session_daily_generation_limit', Number(e.target.value))}
          />
        </div>
        <div className="settings-row">
          <label>{t('settings.label.t2iPromptMode')}</label>
          <select
            value={get('t2i_prompt_mode', 'current')}
            onChange={e => set('t2i_prompt_mode', e.target.value)}
          >
            {T2I_PROMPT_MODE_VALUES.map(v => (
              <option key={v} value={v}>{t(`settings.t2iPromptMode.${v}`)}</option>
            ))}
          </select>
        </div>
        <div className="settings-row">
          <label>{t('settings.label.sessionIllustSize')}</label>
          <select
            value={sizeLabel(get('session_t2i_width', 512), get('session_t2i_height', 512))}
            onChange={e => {
              const p = SIZE_PRESETS.find(p => p.label === e.target.value)
              if (p) setSize('session_t2i_width', 'session_t2i_height', p.w, p.h)
            }}
          >
            {SIZE_PRESETS.map(p => <option key={p.label} value={p.label}>{p.label}</option>)}
          </select>
        </div>
        <div className="settings-row">
          <label title={t('settings.label.autoIllustrate.title')}>{t('settings.label.autoIllustrate')}</label>
          <Toggle checked={get('session_auto_illustrate', false)} onChange={v => set('session_auto_illustrate', v)} />
        </div>
      </div>

      <div className="settings-divider" />

      {/* ── Episode Settings ── */}
      <div className="settings-section">
        <h3>{t('settings.section.episode')}</h3>
        <div className="settings-row">
          <label>{t('settings.label.aiCandidateCount')}</label>
          <div className="count-buttons">
            {[1,2,3,4,5].map(n => (
              <button key={n} className={`count-btn ${candidateCount === n ? 'active' : ''}`}
                onClick={() => onCandidateCountChange(n)}>{n}</button>
            ))}
          </div>
        </div>
        <div className="settings-row">
          <label>{t('settings.label.episodeT2iPromptMode')}</label>
          <select
            value={get('episode_t2i_prompt_mode', 'current')}
            onChange={e => set('episode_t2i_prompt_mode', e.target.value)}
          >
            {T2I_PROMPT_MODE_VALUES.map(v => (
              <option key={v} value={v}>{t(`settings.episodeT2iPromptMode.${v}`)}</option>
            ))}
          </select>
        </div>
        <div className="settings-row">
          <label>{t('settings.label.episodeIllustSize')}</label>
          <select
            value={sizeLabel(get('episode_t2i_width', 1216), get('episode_t2i_height', 832))}
            onChange={e => {
              const p = SIZE_PRESETS.find(p => p.label === e.target.value)
              if (p) setSize('episode_t2i_width', 'episode_t2i_height', p.w, p.h)
            }}
          >
            {SIZE_PRESETS.map(p => <option key={p.label} value={p.label}>{p.label}</option>)}
          </select>
        </div>
      </div>

      <div className="settings-divider" />

      {/* ── Security ── */}
      <div className="settings-section">
        <h3>{t('settings.section.security')}</h3>
        <div className="char-danger-zone">
          <button
            className="danger-btn"
            disabled={jwtRegenerating}
            onClick={async () => {
              if (!window.confirm(t('settings.confirm.jwtSecretRegenerate'))) return
              setJwtRegenerating(true)
              setJwtRegenerateMsg('')
              try {
                const res = await fetch('/api/settings/jwt-secret/regenerate', { method: 'POST' })
                const data = await res.json()
                if (!res.ok) {
                  setJwtRegenerateMsg(t('settings.msg.jwtSecretRegenerateFailed'))
                  return
                }
                setJwtRegenerateMsg(t('settings.msg.jwtSecretRegenerated', { count: String(data.disconnected_connections ?? 0) }))
              } catch {
                setJwtRegenerateMsg(t('settings.msg.jwtSecretRegenerateFailed'))
              } finally {
                setJwtRegenerating(false)
              }
            }}
          >
            {jwtRegenerating ? t('settings.btn.jwtSecretRegenerate.loading') : t('settings.btn.jwtSecretRegenerate')}
          </button>
          <p className="settings-hint">{t('settings.hint.jwtSecretRegenerate')}</p>
          {jwtRegenerateMsg && <p className="settings-hint">{jwtRegenerateMsg}</p>}
        </div>
      </div>

      <div className="settings-divider" />

      {/* ── Remote Access (Cloudflare Tunnel) ──
          AI生成バックエンド(TGW/ComfyUI等、backend-dirsダイアログ)とは性質が違う
          ネットワークツールのため、意図的に別セクションに分けている
          （2026-08-10、混在させたところユーザーから違和感の指摘） */}
      <div className="settings-section">
        <h3>{t('settings.section.remoteAccess')}</h3>
        <div className="settings-row">
          <label>{t('settings.label.cloudflaredDir')}</label>
          <div className="backend-dir-input-row">
            <input
              type="text"
              className="backend-dir-input"
              placeholder={t('settings.cloudflaredDirPlaceholder')}
              value={cloudflaredDir}
              onChange={e => setCloudflaredDir(e.target.value)}
            />
            <button
              className="backend-dir-browse-btn"
              onClick={browseCloudflaredDir}
              disabled={cloudflaredDirBrowsing}
            >📁</button>
          </div>
        </div>
        <p className="settings-hint">{t('settings.hint.cloudflaredDir')}</p>
        <div className="settings-btn-row">
          <button onClick={saveCloudflaredDir} disabled={cloudflaredDirSaving}>
            {t('settings.btn.cloudflaredDirSave')}
          </button>
          {cloudflaredDirMsg && <span className="apikey-msg">{cloudflaredDirMsg}</span>}
        </div>
      </div>

      <div className="settings-divider" />

      <div className="settings-section">
        <h3>{t('settings.section.display')}</h3>
        <div className="settings-row">
          <label>{t('settings.label.language')}</label>
          <select value={get('user_language', 'ja')} onChange={e => { set('user_language', e.target.value); setLang(toLang(e.target.value)) }}>
            {LANG_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
        <div className="settings-row">
          <label>{t('settings.label.darkMode')}</label>
          <Toggle checked={theme === 'dark'} onChange={onThemeToggle} />
        </div>
        <div className="settings-row">
          <label>{t('settings.label.pollInterval')}</label>
          <input
            type="number" min={1} max={60}
            className="settings-number"
            value={get('status_poll_sec', 5)}
            onChange={e => set('status_poll_sec', Number(e.target.value))}
          />
        </div>
      </div>

      <div className="settings-divider" />

      <div className="settings-section">
        <p className="version-info">{appVersion ? `DEF(kari) v${appVersion}` : 'DEF(kari)'}</p>
      </div>

      {showApiKeyDialog && <ApiKeyDialog onClose={() => setShowApiKeyDialog(false)} />}
      {showCompatibleDialog && (
        <CompatibleBackendDialog
          editing={editingBackend}
          onClose={() => setShowCompatibleDialog(false)}
          onSaved={fetchCompatibleBackends}
        />
      )}
      {showBackendDirDialog && <BackendDirDialog onClose={() => setShowBackendDirDialog(false)} />}
      {showModelProfile && (
        <ModelProfileDialog
          model={get(modelKey, llmModelFallback) as string}
          onClose={() => setShowModelProfile(false)}
        />
      )}
      {showT2iProfile && (
        <T2IModelProfileDialog
          model={get(t2iMKey, '') as string}
          onClose={() => setShowT2iProfile(false)}
        />
      )}
      {showCivitai && (
        <CivitaiDialog
          currentModel={get(t2iMKey, '') as string}
          onSelect={id => set(t2iMKey, id)}
          onClose={() => setShowCivitai(false)}
        />
      )}
      {showHf && (
        <HuggingFaceDialog
          currentModel={get(t2iMKey, '') as string}
          onSelect={id => set(t2iMKey, id)}
          onClose={() => setShowHf(false)}
        />
      )}
    </div>
  )
}
