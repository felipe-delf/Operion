import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Plug,
  Server,
  Eye,
  EyeOff,
  CheckCircle2,
  AlertCircle,
  Save,
  Wifi,
  ShieldCheck,
  Trash2,
  RefreshCw,
  ChevronDown,
  ChevronUp,
} from 'lucide-react';
import { API } from '../config';
import { usePlugins } from '../context/pluginContextStore';

const PLUGIN_TABS = [
  {
    key: 'meshcentral',
    label: 'MeshCentral',
    description: 'Conexão com servidor MeshCentral para gerenciamento remoto',
    icon: Server,
  },
];

export default function Plugins() {
  const navigate = useNavigate();
  const { refreshPlugins } = usePlugins();
  const [activeTab, setActiveTab] = useState('meshcentral');

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [collapsedPlugins, setCollapsedPlugins] = useState({});

  const [habilitado, setHabilitado] = useState(false);
  const [serverUrl, setServerUrl] = useState('');
  const [domain, setDomain] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [loginToken, setLoginToken] = useState('');
  const [loginTokenKey, setLoginTokenKey] = useState('');
  const [verifySsl, setVerifySsl] = useState(true);

  const [hasPassword, setHasPassword] = useState(false);
  const [hasLoginToken, setHasLoginToken] = useState(false);
  const [hasLoginTokenKey, setHasLoginTokenKey] = useState(false);
  const [clearPassword, setClearPassword] = useState(false);
  const [clearLoginToken, setClearLoginToken] = useState(false);
  const [clearLoginTokenKey, setClearLoginTokenKey] = useState(false);

  const [showPassword, setShowPassword] = useState(false);
  const [showToken, setShowToken] = useState(false);
  const [showTokenKey, setShowTokenKey] = useState(false);

  const [lastTestStatus, setLastTestStatus] = useState(null);
  const [lastTestMessage, setLastTestMessage] = useState(null);
  const [lastTestAt, setLastTestAt] = useState(null);
  const [updatedBy, setUpdatedBy] = useState(null);

  const [feedback, setFeedback] = useState(null); // { type: 'success' | 'error', text: string, details?: object }

  const formatApiError = (data, fallback) => {
    const detail = data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    if (Array.isArray(detail) && detail.length > 0) {
      return detail.map((item) => item?.msg || JSON.stringify(item)).join(' | ');
    }
    return fallback;
  };

  const applyConfigData = useCallback((data) => {
    setHabilitado(Boolean(data.habilitado));
    setServerUrl(data.server_url || '');
    setDomain(data.domain || '');
    setUsername(data.username || '');
    setVerifySsl(data.verify_ssl !== undefined ? Boolean(data.verify_ssl) : true);
    setHasPassword(Boolean(data.has_password));
    setHasLoginToken(Boolean(data.has_login_token));
    setHasLoginTokenKey(Boolean(data.has_login_token_key));
    setPassword('');
    setLoginToken('');
    setLoginTokenKey('');
    setClearPassword(false);
    setClearLoginToken(false);
    setClearLoginTokenKey(false);
    setLastTestStatus(data.ultimo_teste_status || null);
    setLastTestMessage(data.ultimo_teste_mensagem || null);
    setLastTestAt(data.ultimo_teste_em || null);
    setUpdatedBy(data.atualizado_por || null);
  }, []);

  useEffect(() => {
    const role = localStorage.getItem('role') || '';
    const isAdmin = role === 'Admin' || role === 'Administradores';
    if (!isAdmin) {
      navigate('/dashboard', { replace: true });
      return;
    }

    let active = true;
    const token = localStorage.getItem('token');

    fetch(`${API}/api/plugins/meshcentral`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then(async (res) => {
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(formatApiError(err, 'Erro ao carregar configurações do plugin.'));
        }
        return res.json();
      })
      .then((data) => {
        if (active) {
          applyConfigData(data);
        }
      })
      .catch((err) => {
        if (active) {
          setFeedback({ type: 'error', text: err.message || 'Erro ao carregar plugin MeshCentral.' });
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [navigate, applyConfigData]);

  const handleSave = async (e) => {
    e.preventDefault();
    setFeedback(null);
    setSaving(true);

    const token = localStorage.getItem('token');
    try {
      const res = await fetch(`${API}/api/plugins/meshcentral`, {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          habilitado,
          server_url: serverUrl.trim(),
          domain: domain.trim(),
          username: username.trim(),
          password: password || null,
          login_token: loginToken || null,
          login_token_key: loginTokenKey || null,
          verify_ssl: verifySsl,
          clear_password: clearPassword,
          clear_login_token: clearLoginToken,
          clear_login_token_key: clearLoginTokenKey,
        }),
      });

      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setFeedback({ type: 'error', text: formatApiError(data, 'Não foi possível salvar as configurações.') });
        return;
      }

      applyConfigData(data);
      if (!data.habilitado) {
        localStorage.removeItem('operion_mesh_banner_dismissed');
      }
      await refreshPlugins();
      setFeedback({
        type: 'success',
        text: data.habilitado
          ? 'Configurações salvas e plugin MeshCentral habilitado! O comportamento do Operion foi atualizado.'
          : 'Configurações salvas. O plugin MeshCentral está desabilitado.',
      });
    } catch {
      setFeedback({ type: 'error', text: 'Erro de conexão ao salvar configurações.' });
    } finally {
      setSaving(false);
    }
  };

  const togglePluginCollapse = (pluginKey) => {
    setCollapsedPlugins((prev) => ({
      ...prev,
      [pluginKey]: !prev[pluginKey],
    }));
  };

  const handleSyncDevices = async () => {
    setFeedback(null);
    setSyncing(true);

    const token = localStorage.getItem('token');
    try {
      const res = await fetch(`${API}/api/meshcentral/sync?force=true`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${token}`,
        },
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setFeedback({
          type: 'error',
          text: formatApiError(data, 'Não foi possível atualizar a lista de computadores do MeshCentral.'),
        });
        return;
      }

      setFeedback({
        type: 'success',
        text: `Lista de computadores atualizada! ${data.synced_devices ?? 0} dispositivo(s) em ${data.lojas_count ?? 0} loja(s) sincronizado(s).`,
      });
    } catch {
      setFeedback({ type: 'error', text: 'Erro de rede ao sincronizar computadores do MeshCentral.' });
    } finally {
      setSyncing(false);
    }
  };

  const handleTestConnection = async () => {
    setFeedback(null);
    setTesting(true);

    const token = localStorage.getItem('token');
    try {
      const payload = {
        server_url: serverUrl.trim(),
        domain: domain.trim(),
        username: username.trim(),
        verify_ssl: verifySsl,
      };
      if (password) payload.password = password;
      if (loginToken) payload.login_token = loginToken;

      const res = await fetch(`${API}/api/plugins/meshcentral/test`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      });

      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setFeedback({ type: 'error', text: formatApiError(data, 'Falha ao testar conexão com o MeshCentral.') });
        return;
      }

      setLastTestStatus(data.connected ? 'conectado' : 'erro');
      setLastTestMessage(data.message);
      setLastTestAt(new Date().toISOString());

      setFeedback({
        type: data.connected ? 'success' : 'error',
        text: data.message,
        details: data.server_info || null,
      });
    } catch {
      setFeedback({ type: 'error', text: 'Erro de rede ao tentar testar a conexão.' });
    } finally {
      setTesting(false);
    }
  };

  return (
    <div style={{ maxWidth: '960px', margin: '0 auto' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.5rem', flexWrap: 'wrap', gap: '1rem' }}>
        <div>
          <h2 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: '10px' }}>
            <Plug size={24} color="#818cf8" /> Plugins do Operion
          </h2>
          <p style={{ margin: '6px 0 0', color: 'var(--text-muted)', fontSize: '0.92rem' }}>
            Gerencie integrações externas exclusivas para administradores. Ao habilitar um plugin, o comportamento do aplicativo é adaptado automaticamente.
          </p>
        </div>
      </div>

      {/* Abas de Plugins */}
      <div className="plugins-tabs-bar" role="tablist" aria-label="Plugins disponíveis">
        {PLUGIN_TABS.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeTab === tab.key;
          const isEnabled = tab.key === 'meshcentral' && habilitado;

          return (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={isActive}
              onClick={() => setActiveTab(tab.key)}
              className={`plugin-tab-btn ${isActive ? 'active' : ''}`}
            >
              <Icon size={16} />
              <span>{tab.label}</span>
              <span
                className={`plugin-status-pill ${isEnabled ? 'enabled' : 'disabled'}`}
              >
                {isEnabled ? 'Habilitado' : 'Desabilitado'}
              </span>
            </button>
          );
        })}
      </div>

      {activeTab === 'meshcentral' && (
        <div className="glass-panel" style={{ padding: '1.75rem' }}>
          {loading ? (
            <p style={{ color: 'var(--text-muted)', margin: 0 }}>Carregando configurações do MeshCentral...</p>
          ) : (
            <form onSubmit={handleSave}>
              {/* Cabeçalho do Plugin + Toggle de Habilitação */}
              <div className="plugin-header-card">
                <div style={{ display: 'flex', alignItems: 'center', gap: '14px' }}>
                  <div className="plugin-icon-box">
                    <Server size={24} color="#818cf8" />
                  </div>
                  <div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
                      <h3 style={{ margin: 0, fontSize: '1.15rem' }}>MeshCentral</h3>
                      <span className={`plugin-status-pill ${habilitado ? 'enabled' : 'disabled'}`}>
                        {habilitado ? 'Plugin Ativo' : 'Plugin Inativo'}
                      </span>
                      {lastTestStatus && (
                        <span
                          className={`plugin-status-pill ${
                            lastTestStatus === 'conectado' ? 'enabled' : 'error'
                          }`}
                        >
                          {lastTestStatus === 'conectado' ? 'Conexão OK' : 'Falha na Conexão'}
                        </span>
                      )}
                    </div>
                    <p style={{ margin: '4px 0 0', fontSize: '0.85rem', color: 'var(--text-muted)' }}>
                      Conecte seu servidor MeshCentral ao Operion. Quando habilitado, altera o comportamento do app para operar integrado ao MeshCentral.
                    </p>
                  </div>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexShrink: 0 }}>
                  <label className="plugin-toggle-label">
                    <input
                      type="checkbox"
                      checked={habilitado}
                      onChange={(e) => setHabilitado(e.target.checked)}
                      aria-label="Habilitar plugin MeshCentral"
                    />
                    <span>{habilitado ? 'Habilitado' : 'Desabilitado'}</span>
                  </label>
                  <button
                    type="button"
                    className="btn secondary-btn"
                    onClick={() => togglePluginCollapse('meshcentral')}
                    aria-expanded={!collapsedPlugins.meshcentral}
                    aria-label={collapsedPlugins.meshcentral ? 'Expandir plugin MeshCentral' : 'Minimizar plugin MeshCentral'}
                    style={{ padding: '6px 10px', fontSize: '0.82rem' }}
                  >
                    {collapsedPlugins.meshcentral ? <ChevronDown size={15} /> : <ChevronUp size={15} />}
                    <span>{collapsedPlugins.meshcentral ? 'Expandir' : 'Minimizar'}</span>
                  </button>
                </div>
              </div>

              {!collapsedPlugins.meshcentral && (
                <>

              {feedback && (
                <div
                  role="alert"
                  className={`plugin-feedback ${feedback.type === 'success' ? 'success' : 'error'}`}
                >
                  <div style={{ display: 'flex', alignItems: 'flex-start', gap: '10px' }}>
                    {feedback.type === 'success' ? (
                      <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: '2px' }} />
                    ) : (
                      <AlertCircle size={18} style={{ flexShrink: 0, marginTop: '2px' }} />
                    )}
                    <div>
                      <div style={{ fontWeight: 600 }}>{feedback.text}</div>
                      {feedback.details && (
                        <div style={{ fontSize: '0.82rem', marginTop: '4px', opacity: 0.9 }}>
                          {feedback.details.server_name && <span>Servidor: {feedback.details.server_name} · </span>}
                          {feedback.details.server_version && <span>Versão: {feedback.details.server_version} · </span>}
                          {feedback.details.connected_user && <span>Usuário autenticado: {feedback.details.connected_user}</span>}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              )}

              {/* Formulário de Credenciais */}
              <div className="plugin-form-grid">
                <div style={{ gridColumn: '1 / -1' }}>
                  <label htmlFor="mesh-server-url" className="plugin-field-label">
                    URL do Servidor MeshCentral
                  </label>
                  <input
                    id="mesh-server-url"
                    type="url"
                    className="form-input"
                    value={serverUrl}
                    onChange={(e) => setServerUrl(e.target.value)}
                    placeholder="https://mesh.suaempresa.com:443"
                  />
                  <small className="plugin-field-hint">
                    Informe o endereço completo com http:// ou https:// (sem /control.ashx no final).
                  </small>
                </div>

                <div>
                  <label htmlFor="mesh-username" className="plugin-field-label">
                    Usuário
                  </label>
                  <input
                    id="mesh-username"
                    type="text"
                    className="form-input"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="admin"
                    autoComplete="username"
                  />
                </div>

                <div>
                  <label htmlFor="mesh-domain" className="plugin-field-label">
                    Domínio MeshCentral (opcional)
                  </label>
                  <input
                    id="mesh-domain"
                    type="text"
                    className="form-input"
                    value={domain}
                    onChange={(e) => setDomain(e.target.value)}
                    placeholder="Deixe vazio para o domínio padrão"
                  />
                </div>

                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <label htmlFor="mesh-password" className="plugin-field-label">
                      Senha
                    </label>
                    {hasPassword && !clearPassword && (
                      <button
                        type="button"
                        className="plugin-clear-link"
                        onClick={() => {
                          setClearPassword(true);
                          setPassword('');
                        }}
                      >
                        <Trash2 size={12} /> Limpar senha salva
                      </button>
                    )}
                  </div>
                  <div style={{ position: 'relative' }}>
                    <input
                      id="mesh-password"
                      type={showPassword ? 'text' : 'password'}
                      className="form-input"
                      style={{ paddingRight: '42px' }}
                      value={password}
                      onChange={(e) => {
                        setPassword(e.target.value);
                        if (e.target.value) setClearPassword(false);
                      }}
                      placeholder={
                        clearPassword
                          ? 'Senha será removida ao salvar'
                          : hasPassword
                          ? '•••••••• (salva — deixe vazio para manter)'
                          : 'Digite a senha do MeshCentral'
                      }
                      autoComplete="current-password"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((v) => !v)}
                      aria-label={showPassword ? 'Ocultar senha' : 'Mostrar senha'}
                      className="plugin-eye-btn"
                    >
                      {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                </div>

                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <label htmlFor="mesh-token" className="plugin-field-label">
                      Token de Login / 2FA (opcional)
                    </label>
                    {hasLoginToken && !clearLoginToken && (
                      <button
                        type="button"
                        className="plugin-clear-link"
                        onClick={() => {
                          setClearLoginToken(true);
                          setLoginToken('');
                        }}
                      >
                        <Trash2 size={12} /> Limpar token salvo
                      </button>
                    )}
                  </div>
                  <div style={{ position: 'relative' }}>
                    <input
                      id="mesh-token"
                      type={showToken ? 'text' : 'password'}
                      className="form-input"
                      style={{ paddingRight: '42px' }}
                      value={loginToken}
                      onChange={(e) => {
                        setLoginToken(e.target.value);
                        if (e.target.value) setClearLoginToken(false);
                      }}
                      placeholder={
                        clearLoginToken
                          ? 'Token será removido ao salvar'
                          : hasLoginToken
                          ? '•••••••• (salvo — deixe vazio para manter)'
                          : 'Login Token ou código 2FA (se aplicável)'
                      }
                      autoComplete="off"
                    />
                    <button
                      type="button"
                      onClick={() => setShowToken((v) => !v)}
                      aria-label={showToken ? 'Ocultar token' : 'Mostrar token'}
                      className="plugin-eye-btn"
                    >
                      {showToken ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                </div>

                <div style={{ gridColumn: '1 / -1' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <label htmlFor="mesh-token-key" className="plugin-field-label">
                      Chave loginTokenKey (opcional — SSO por usuário estilo Tactical RMM)
                    </label>
                    {hasLoginTokenKey && !clearLoginTokenKey && (
                      <button
                        type="button"
                        className="plugin-clear-link"
                        onClick={() => {
                          setClearLoginTokenKey(true);
                          setLoginTokenKey('');
                        }}
                      >
                        <Trash2 size={12} /> Limpar chave salva
                      </button>
                    )}
                  </div>
                  <div style={{ position: 'relative' }}>
                    <input
                      id="mesh-token-key"
                      type={showTokenKey ? 'text' : 'password'}
                      className="form-input"
                      style={{ paddingRight: '42px' }}
                      value={loginTokenKey}
                      onChange={(e) => {
                        setLoginTokenKey(e.target.value);
                        if (e.target.value) setClearLoginTokenKey(false);
                      }}
                      placeholder={
                        clearLoginTokenKey
                          ? 'Chave será removida ao salvar'
                          : hasLoginTokenKey
                          ? '•••••••• (salva — deixe vazio para manter)'
                          : 'Saída de: node meshcentral --logintokenkey (opcional)'
                      }
                      autoComplete="off"
                    />
                    <button
                      type="button"
                      onClick={() => setShowTokenKey((v) => !v)}
                      aria-label={showTokenKey ? 'Ocultar chave' : 'Mostrar chave'}
                      className="plugin-eye-btn"
                    >
                      {showTokenKey ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                  <small className="plugin-field-hint">
                    Se informada, gera token efêmero individual por usuário via ?login= (como no Tactical RMM). Caso contrário, o Operion cria e usa um Login Token por usuário automaticamente.
                  </small>
                </div>

                <div style={{ gridColumn: '1 / -1', marginTop: '4px' }}>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', cursor: 'pointer', fontSize: '0.9rem' }}>
                    <input
                      type="checkbox"
                      checked={!verifySsl}
                      onChange={(e) => setVerifySsl(!e.target.checked)}
                    />
                    <span>Ignorar verificação de certificado SSL (útil para certificados autoassinados em rede interna)</span>
                  </label>
                </div>
              </div>

              {/* Metadados do último teste/salvamento */}
              {(lastTestMessage || updatedBy) && (
                <div className="plugin-meta-box">
                  <ShieldCheck size={16} color="#818cf8" style={{ flexShrink: 0 }} />
                  <div style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
                    {lastTestMessage && (
                      <div>
                        <strong>Último teste:</strong> {lastTestMessage}
                        {lastTestAt ? ` (${new Date(lastTestAt).toLocaleString()})` : ''}
                      </div>
                    )}
                    {updatedBy && (
                      <div>
                        <strong>Última atualização por:</strong> {updatedBy}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* Ações */}
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '12px', marginTop: '1.5rem', flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn secondary-btn"
                  onClick={handleSyncDevices}
                  disabled={syncing || testing || saving || !habilitado}
                  title={!habilitado ? 'Habilite e salve o plugin para sincronizar os computadores' : 'Sincronizar computadores do MeshCentral'}
                >
                  <RefreshCw size={16} />
                  {syncing ? 'Atualizando computadores...' : 'Atualizar Computadores'}
                </button>
                <button
                  type="button"
                  className="btn secondary-btn"
                  onClick={handleTestConnection}
                  disabled={testing || saving || syncing}
                >
                  <Wifi size={16} />
                  {testing ? 'Testando conexão...' : 'Testar Conexão'}
                </button>
                <button
                  type="submit"
                  className="btn"
                  disabled={saving || testing || syncing}
                >
                  <Save size={16} />
                  {saving ? 'Salvando...' : 'Salvar Configurações'}
                </button>
              </div>
                </>
              )}
            </form>
          )}
        </div>
      )}
    </div>
  );
}
