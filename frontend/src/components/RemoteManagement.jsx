import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  MonitorPlay,
  Terminal,
  FolderOpen,
  KeyRound,
  Package,
  SquareTerminal,
  RefreshCw,
  Trash2,
  Search,
  Send,
  ShieldAlert,
  ChevronRight,
  Plus,
  Pencil,
  X,
} from 'lucide-react';
import { API as BASE_API } from '../config';

const API = `${BASE_API}/api`;

const TABS = [
  { key: 'desktop',  label: 'Área de Trabalho', perm: 'MESHCENTRAL_DESKTOP',  icon: MonitorPlay,    nativeMode: 'desktop' },
  { key: 'terminal', label: 'Terminal',         perm: 'MESHCENTRAL_TERMINAL', icon: Terminal,       nativeMode: 'terminal' },
  { key: 'files',    label: 'Arquivos',         perm: 'MESHCENTRAL_FILES',    icon: FolderOpen,     nativeMode: 'files' },
  { key: 'registry', label: 'Registro',         perm: 'MESHCENTRAL_REGISTRY', icon: KeyRound },
  { key: 'software', label: 'Software',         perm: 'MESHCENTRAL_SOFTWARE', icon: Package },
  { key: 'console',  label: 'Console',          perm: 'MESHCENTRAL_CONSOLE',  icon: SquareTerminal },
];

const SOFTWARE_PAGE_SIZE = 20;

const CATEGORY_LABELS = {
  SERVIDOR: 'Servidor',
  PDV: 'Caixas',
  BALCAO: 'Balcões',
  GERENCIA: 'Gerência',
};

function NativeMeshTab({ deviceId, mode, headers, initialSession = null }) {
  const [url, setUrl] = useState(() => {
    if (!initialSession || initialSession.error) return '';
    const nextDirect = initialSession.view_url || '';
    const nextProxy = initialSession.proxy_path ? `${window.location.origin}${initialSession.proxy_path}` : '';
    const preferDirect = Boolean(initialSession.prefer_direct && nextDirect);
    return preferDirect ? nextDirect : (nextProxy || nextDirect);
  });
  const [loading, setLoading] = useState(() => !initialSession);
  const [error, setError] = useState(() => initialSession?.error || '');
  const usedInitialRef = useRef(Boolean(initialSession));

  const applySessionData = useCallback((data) => {
    const nextDirect = data.view_url || '';
    const nextProxy = data.proxy_path ? `${window.location.origin}${data.proxy_path}` : '';
    const preferDirect = Boolean(data.prefer_direct && nextDirect);
    setUrl(preferDirect ? nextDirect : (nextProxy || nextDirect));
  }, []);

  const loadSession = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const res = await fetch(
        `${window.location.origin}/api/meshcentral/devices/${deviceId}/session?mode=${mode}`,
        { headers },
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'Erro ao iniciar sessão no MeshCentral.');
      applySessionData(data);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }, [deviceId, mode, headers, applySessionData]);

  useEffect(() => {
    if (usedInitialRef.current) {
      usedInitialRef.current = false;
      return;
    }
    loadSession();
  }, [loadSession]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', width: '100%', minHeight: 0 }}>
      <div style={{
        height: '32px',
        padding: '0 10px',
        background: '#0b1220',
        borderBottom: '1px solid rgba(148,163,184,0.12)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'flex-end',
        gap: '8px',
        flexShrink: 0,
      }}>
        <button
          type="button"
          className="btn secondary-btn"
          style={{ padding: '2px 9px', fontSize: '11px' }}
          onClick={loadSession}
          disabled={loading}
        >
          <RefreshCw size={11} /> Reconectar
        </button>
      </div>
      {error ? (
        <div style={{ margin: '1rem', padding: '1rem', borderRadius: '8px', background: 'rgba(239,68,68,0.12)', color: '#fca5a5' }}>
          {error}
        </div>
      ) : loading ? (
        <div style={{ padding: '2rem', color: '#94a3b8' }}>Conectando ao MeshCentral...</div>
      ) : (
        <iframe
          title={`MeshCentral ${mode}`}
          src={url}
          allowFullScreen
          allow="fullscreen; clipboard-read; clipboard-write"
          style={{ flex: 1, width: '100%', height: '100%', border: 'none', background: '#020617' }}
        />
      )}
    </div>
  );
}

export default function RemoteManagement() {
  const { deviceId } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();

  const token = localStorage.getItem('token');
  const headers = useMemo(() => ({ Authorization: `Bearer ${token}` }), [token]);

  const [device, setDevice] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const requestedTab = searchParams.get('tab') || 'desktop';
  const initialTabRef = useRef(requestedTab);
  const [activeTab, setActiveTab] = useState(requestedTab);
  const [mountedTabs, setMountedTabs] = useState([]);
  const [prefetchedSessions, setPrefetchedSessions] = useState({});

  // Registry state
  const [regHive, setRegHive] = useState('HKLM');
  const [regSubkey, setRegSubkey] = useState('SOFTWARE\\Microsoft\\Windows\\CurrentVersion');
  const [regSubkeys, setRegSubkeys] = useState([]);
  const [regValues, setRegValues] = useState([]);
  const [regBusy, setRegBusy] = useState(false);
  const [newRegName, setNewRegName] = useState('');
  const [newRegType, setNewRegType] = useState('String');
  const [newRegValue, setNewRegValue] = useState('');
  const [regModalOpen, setRegModalOpen] = useState(false);
  const [regModalMode, setRegModalMode] = useState('add');
  const [regSaving, setRegSaving] = useState(false);
  const [regModalError, setRegModalError] = useState('');

  // Software state
  const [softwareList, setSoftwareList] = useState([]);
  const [softwareFilter, setSoftwareFilter] = useState('');
  const [softwarePage, setSoftwarePage] = useState(1);
  const [softwareBusy, setSoftwareBusy] = useState(false);
  const [softwareError, setSoftwareError] = useState('');
  const [uninstallingName, setUninstallingName] = useState('');
  const softwareInFlightRef = useRef(false);

  // Console state
  const [consoleCmd, setConsoleCmd] = useState('');
  const [consoleLogs, setConsoleLogs] = useState([]);
  const [consoleBusy, setConsoleBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError('');
    setPrefetchedSessions({});

    const targetTab = initialTabRef.current;
    const nativeTab = TABS.find((t) => t.key === targetTab && t.nativeMode);

    const devicePromise = fetch(`${API}/meshcentral/devices/${deviceId}`, { headers })
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || 'Não foi possível carregar o dispositivo.');
        return data;
      });

    const sessionPromise = nativeTab
      ? fetch(
          `${window.location.origin}/api/meshcentral/devices/${deviceId}/session?mode=${nativeTab.nativeMode}`,
          { headers },
        )
          .then(async (res) => {
            const data = await res.json().catch(() => ({}));
            if (!res.ok) return { error: data.detail || 'Erro ao iniciar sessão no MeshCentral.' };
            return data;
          })
          .catch((err) => ({ error: err.message }))
      : Promise.resolve(null);

    Promise.all([devicePromise, sessionPromise])
      .then(([data, sessionData]) => {
        if (cancelled) return;
        setDevice(data);
        const allowed = data.allowed_permissions || [];
        const allowedList = TABS.filter((t) => allowed.includes(t.perm));
        const initial = allowedList.some((t) => t.key === targetTab)
          ? targetTab
          : (allowedList[0]?.key || targetTab);
        if (sessionData && nativeTab && initial === nativeTab.key) {
          setPrefetchedSessions({ [nativeTab.nativeMode]: sessionData });
        }
        setActiveTab(initial);
        setMountedTabs((prev) => (prev.includes(initial) ? prev : [...prev, initial]));
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [deviceId, headers]);

  const allowedTabs = useMemo(() => {
    const allowed = device?.allowed_permissions || [];
    return TABS.filter((t) => allowed.includes(t.perm));
  }, [device]);

  const selectTab = (tabKey) => {
    setActiveTab(tabKey);
    setMountedTabs((prev) => (prev.includes(tabKey) ? prev : [...prev, tabKey]));
    setSearchParams({ tab: tabKey }, { replace: true });
  };

  // Registry loader (lazy)
  const loadRegistry = useCallback(async (hive = regHive, subkey = regSubkey) => {
    setRegBusy(true);
    try {
      const res = await fetch(`${API}/meshcentral/devices/${deviceId}/registry`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...headers },
        body: JSON.stringify({ action: 'list', hive, subkey }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'Erro ao consultar registro.');
      setRegHive(hive);
      setRegSubkey(subkey);
      setRegSubkeys(Array.isArray(data.subkeys) ? data.subkeys : []);
      setRegValues(Array.isArray(data.values) ? data.values : []);
    } catch (err) {
      alert(err.message);
    } finally {
      setRegBusy(false);
    }
  }, [deviceId, headers, regHive, regSubkey]);

  useEffect(() => {
    if (device && mountedTabs.includes('registry') && allowedTabs.some((t) => t.key === 'registry') && regSubkeys.length === 0 && regValues.length === 0) {
      loadRegistry(regHive, regSubkey);
    }
  }, [device, mountedTabs, allowedTabs]); // eslint-disable-line react-hooks/exhaustive-deps

  // Software loader (lazy)
  const loadSoftware = useCallback(async () => {
    if (softwareInFlightRef.current) return;
    softwareInFlightRef.current = true;
    setSoftwareBusy(true);
    setSoftwareError('');
    try {
      const res = await fetch(`${API}/meshcentral/devices/${deviceId}/software`, { headers });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'Erro ao listar softwares.');
      if (data.ok === false) throw new Error(data.output || 'Erro ao listar softwares.');
      setSoftwareList(Array.isArray(data.items) ? data.items : []);
    } catch (err) {
      setSoftwareError(err.message);
    } finally {
      softwareInFlightRef.current = false;
      setSoftwareBusy(false);
    }
  }, [deviceId, headers]);

  useEffect(() => {
    if (device && mountedTabs.includes('software') && allowedTabs.some((t) => t.key === 'software') && softwareList.length === 0) {
      loadSoftware();
    }
  }, [device, mountedTabs, allowedTabs]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleUninstallSoftware = async (sw) => {
    if (!sw?.name || uninstallingName) return;
    if (!window.confirm(`Deseja realmente desinstalar "${sw.name}" deste computador?`)) return;
    setUninstallingName(sw.name);
    setSoftwareError('');
    try {
      const res = await fetch(`${API}/meshcentral/devices/${deviceId}/software/uninstall`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...headers },
        body: JSON.stringify({ name: sw.name }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Erro ao desinstalar ${sw.name}.`);
      await loadSoftware();
    } catch (err) {
      setSoftwareError(err.message);
    } finally {
      setUninstallingName('');
    }
  };

  const openAddRegistryModal = () => {
    setRegModalMode('add');
    setNewRegName('');
    setNewRegType('String');
    setNewRegValue('');
    setRegModalError('');
    setRegModalOpen(true);
  };

  const openEditRegistryModal = (item) => {
    const validTypes = ['String', 'DWord', 'QWord', 'ExpandString'];
    const normalizedType = validTypes.find(
      (t) => t.toLowerCase() === String(item?.type || '').toLowerCase(),
    ) || 'String';
    setRegModalMode('edit');
    setNewRegName(item?.name || '');
    setNewRegType(normalizedType);
    setNewRegValue(item?.value ?? '');
    setRegModalError('');
    setRegModalOpen(true);
  };

  const handleSetRegistry = async (e) => {
    e.preventDefault();
    if (!newRegName.trim() || regSaving) return;
    setRegSaving(true);
    setRegModalError('');
    try {
      const res = await fetch(`${API}/meshcentral/devices/${deviceId}/registry`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...headers },
        body: JSON.stringify({
          action: 'set',
          hive: regHive,
          subkey: regSubkey,
          name: newRegName.trim(),
          value: newRegValue,
          reg_type: newRegType,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'Erro ao salvar valor no registro.');
      if (data.ok === false) throw new Error(data.output || 'Erro ao salvar valor no registro.');
      setRegModalOpen(false);
      setNewRegName('');
      setNewRegValue('');
      loadRegistry(regHive, regSubkey);
    } catch (err) {
      setRegModalError(err.message);
    } finally {
      setRegSaving(false);
    }
  };

  const handleDeleteRegistry = async (name) => {
    if (!window.confirm(`Excluir valor "${name}"?`)) return;
    await fetch(`${API}/meshcentral/devices/${deviceId}/registry`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...headers },
      body: JSON.stringify({ action: 'delete', hive: regHive, subkey: regSubkey, name }),
    });
    loadRegistry(regHive, regSubkey);
  };

  const handleRunConsole = async (e) => {
    e.preventDefault();
    if (!consoleCmd.trim() || consoleBusy) return;
    const cmd = consoleCmd.trim();
    setConsoleCmd('');
    setConsoleBusy(true);
    try {
      const res = await fetch(`${API}/meshcentral/devices/${deviceId}/console`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...headers },
        body: JSON.stringify({ command: cmd }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'Erro no console do agente.');
      setConsoleLogs((prev) => [...prev, { cmd, output: data.output || '(enviado)' }]);
    } catch (err) {
      setConsoleLogs((prev) => [...prev, { cmd, output: `Erro: ${err.message}`, error: true }]);
    } finally {
      setConsoleBusy(false);
    }
  };

  if (loading) {
    return (
      <div style={{ height: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', background: '#020617', color: '#94a3b8' }}>
        Carregando gerenciamento remoto...
      </div>
    );
  }

  if (error || !device) {
    return (
      <div style={{ height: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', background: '#020617', padding: '1.5rem' }}>
        <div className="glass-panel" style={{ padding: '2rem', maxWidth: '520px', textAlign: 'center' }}>
          <ShieldAlert size={36} color="#ef4444" style={{ marginBottom: '12px' }} />
          <h3 style={{ marginTop: 0 }}>Acesso Indisponível</h3>
          <p style={{ color: 'var(--text-muted)' }}>{error || 'Dispositivo não encontrado.'}</p>
          <button className="btn" onClick={() => navigate('/dashboard')}>Voltar ao Dashboard</button>
        </div>
      </div>
    );
  }

  const filteredSoftware = softwareList.filter((s) =>
    !softwareFilter.trim()
    || (s.name || '').toLowerCase().includes(softwareFilter.toLowerCase())
    || (s.publisher || '').toLowerCase().includes(softwareFilter.toLowerCase())
  );
  const totalSoftwarePages = Math.max(1, Math.ceil(filteredSoftware.length / SOFTWARE_PAGE_SIZE));
  const currentSoftwarePage = Math.min(softwarePage, totalSoftwarePages);
  const paginatedSoftware = filteredSoftware.slice(
    (currentSoftwarePage - 1) * SOFTWARE_PAGE_SIZE,
    currentSoftwarePage * SOFTWARE_PAGE_SIZE,
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100vh', width: '100vw', background: '#020617', color: '#e2e8f0', overflow: 'hidden' }}>
      {/* ── Cabeçalho estilo Tactical RMM com identificação do computador ── */}
      <header style={{
        padding: '8px 14px',
        background: '#0f172a',
        borderBottom: '1px solid rgba(148,163,184,0.18)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '12px',
        flexShrink: 0,
        flexWrap: 'wrap',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <strong style={{ fontSize: '0.98rem', color: '#f8fafc' }}>{device.name}</strong>
          <span className={`status-badge status-${device.online ? 'online' : 'offline'}`} style={{ fontSize: '10px', padding: '2px 7px' }}>
            {device.online ? 'ONLINE' : 'OFFLINE'}
          </span>
          <span style={{ fontSize: '11px', padding: '2px 8px', borderRadius: '999px', background: 'rgba(129,140,248,0.18)', color: '#a5b4fc', fontWeight: 600 }}>
            {CATEGORY_LABELS[device.tipo] || device.tipo}
          </span>
          {device.group_name && (
            <span style={{ fontSize: '11px', padding: '2px 8px', borderRadius: '999px', background: 'rgba(56,189,248,0.14)', color: '#7dd3fc', fontWeight: 600 }}>
              {device.group_name}
            </span>
          )}
          <span style={{ fontSize: '12px', color: '#94a3b8' }}>
            {device.ip ? `IP: ${device.ip}` : ''}
            {device.os_version ? ` · ${device.os_version}` : ''}
          </span>
        </div>
      </header>

      {/* ── Abas de navegação horizontais estilo Tactical RMM ── */}
      <nav aria-label="Funcionalidades remotas" style={{
        display: 'flex',
        alignItems: 'center',
        gap: '4px',
        padding: '0 12px',
        background: '#0b1220',
        borderBottom: '1px solid rgba(148,163,184,0.18)',
        overflowX: 'auto',
        flexShrink: 0,
      }}>
        {allowedTabs.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeTab === tab.key;
          return (
            <button
              key={tab.key}
              type="button"
              onClick={() => selectTab(tab.key)}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '7px',
                padding: '9px 14px',
                background: isActive ? 'rgba(129,140,248,0.14)' : 'transparent',
                border: 'none',
                borderBottom: isActive ? '2px solid #818cf8' : '2px solid transparent',
                color: isActive ? '#f8fafc' : '#94a3b8',
                fontSize: '13px',
                fontWeight: isActive ? 600 : 500,
                cursor: 'pointer',
                whiteSpace: 'nowrap',
              }}
            >
              <Icon size={14} color={isActive ? '#818cf8' : '#64748b'} />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </nav>

      {/* ── Área de conteúdo: lazy-loaded e mantida montada para preservar sessões ativas ── */}
      <div style={{ flex: 1, minHeight: 0, position: 'relative', overflow: 'hidden' }}>
        {allowedTabs.length === 0 && (
          <div style={{ padding: '2rem', textAlign: 'center', color: '#94a3b8' }}>
            Você não possui permissões habilitadas para gerenciar este equipamento.
          </div>
        )}

        {/* Abas nativas MeshCentral (Área de Trabalho, Terminal, Arquivos) */}
        {allowedTabs.filter((t) => t.nativeMode).map((tab) => (
          mountedTabs.includes(tab.key) && (
            <div
              key={tab.key}
              style={{
                display: activeTab === tab.key ? 'flex' : 'none',
                height: '100%',
                width: '100%',
                flexDirection: 'column',
              }}
            >
              <NativeMeshTab
                deviceId={deviceId}
                mode={tab.nativeMode}
                headers={headers}
                initialSession={prefetchedSessions[tab.nativeMode] || null}
              />
            </div>
          )
        ))}

        {/* Registro (Registry) */}
        {allowedTabs.some((t) => t.key === 'registry') && mountedTabs.includes('registry') && (
          <div style={{ display: activeTab === 'registry' ? 'flex' : 'none', flexDirection: 'column', height: '100%', padding: '12px', gap: '10px', boxSizing: 'border-box' }}>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <select className="form-input" value={regHive} onChange={(e) => loadRegistry(e.target.value, '')} style={{ width: '110px' }}>
                {['HKLM', 'HKCU', 'HKCR', 'HKU', 'HKCC'].map((h) => <option key={h} value={h}>{h}</option>)}
              </select>
              <input
                type="text"
                className="form-input"
                value={regSubkey}
                onChange={(e) => setRegSubkey(e.target.value)}
                placeholder="Caminho da subchave..."
                style={{ flex: 1 }}
              />
              <button type="button" className="btn" onClick={() => loadRegistry(regHive, regSubkey)} disabled={regBusy}>
                {regBusy ? 'Consultando...' : 'Consultar'}
              </button>
              <button type="button" className="btn secondary-btn" onClick={openAddRegistryModal}>
                <Plus size={14} /> Adicionar Registro
              </button>
            </div>

            <div style={{ display: 'flex', gap: '12px', flex: 1, minHeight: 0 }}>
              <div style={{ width: '32%', overflowY: 'auto', border: '1px solid rgba(255,255,255,0.08)', borderRadius: '8px', padding: '6px' }}>
                <div style={{ fontSize: '11px', fontWeight: 700, color: '#94a3b8', padding: '4px 6px' }}>SUBCHAVES</div>
                {regSubkey && (
                  <button
                    type="button"
                    onClick={() => {
                      const parts = regSubkey.split('\\');
                      parts.pop();
                      loadRegistry(regHive, parts.join('\\'));
                    }}
                    style={{ width: '100%', textAlign: 'left', padding: '6px 8px', background: 'transparent', border: 'none', color: '#818cf8', cursor: 'pointer', fontSize: '12px' }}
                  >
                    .. (Voltar)
                  </button>
                )}
                {regSubkeys.map((sk) => (
                  <button
                    key={sk}
                    type="button"
                    onClick={() => loadRegistry(regHive, regSubkey ? `${regSubkey}\\${sk}` : sk)}
                    style={{ width: '100%', display: 'flex', alignItems: 'center', gap: '6px', textAlign: 'left', padding: '6px 8px', background: 'transparent', border: 'none', color: '#e2e8f0', cursor: 'pointer', fontSize: '12.5px' }}
                  >
                    <ChevronRight size={13} color="#94a3b8" />
                    <span>{sk}</span>
                  </button>
                ))}
              </div>

              <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '8px', minHeight: 0 }}>
                <div style={{ flex: 1, overflowY: 'auto', border: '1px solid rgba(255,255,255,0.08)', borderRadius: '8px' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12.5px' }}>
                    <thead>
                      <tr style={{ textAlign: 'left', borderBottom: '1px solid rgba(255,255,255,0.1)' }}>
                        <th style={{ padding: '8px' }}>Nome</th>
                        <th style={{ padding: '8px' }}>Tipo</th>
                        <th style={{ padding: '8px' }}>Valor</th>
                        <th style={{ padding: '8px', width: '76px', textAlign: 'right' }}>Ações</th>
                      </tr>
                    </thead>
                    <tbody>
                      {regValues.map((v, idx) => (
                        <tr key={idx} style={{ borderBottom: '1px solid rgba(255,255,255,0.05)' }}>
                          <td style={{ padding: '7px 8px', fontWeight: 500 }}>{v.name}</td>
                          <td style={{ padding: '7px 8px', color: '#94a3b8' }}>{v.type}</td>
                          <td style={{ padding: '7px 8px', wordBreak: 'break-all' }}>{v.value}</td>
                          <td style={{ padding: '7px 8px', textAlign: 'right', whiteSpace: 'nowrap' }}>
                            {v.name !== '(Padrão)' && (
                              <>
                                <button
                                  type="button"
                                  title="Editar valor"
                                  onClick={() => openEditRegistryModal(v)}
                                  style={{ background: 'transparent', border: 'none', color: '#818cf8', cursor: 'pointer', marginRight: '6px' }}
                                >
                                  <Pencil size={13} />
                                </button>
                                <button
                                  type="button"
                                  title="Excluir valor"
                                  onClick={() => handleDeleteRegistry(v.name)}
                                  style={{ background: 'transparent', border: 'none', color: '#f87171', cursor: 'pointer' }}
                                >
                                  <Trash2 size={13} />
                                </button>
                              </>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>

            {regModalOpen && (
              <div
                role="dialog"
                aria-modal="true"
                aria-label={regModalMode === 'edit' ? 'Editar registro' : 'Adicionar registro'}
                style={{
                  position: 'fixed',
                  inset: 0,
                  background: 'rgba(2, 6, 23, 0.72)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  zIndex: 50,
                  padding: '16px',
                }}
                onClick={() => !regSaving && setRegModalOpen(false)}
              >
                <div
                  className="glass-panel"
                  style={{
                    width: '100%',
                    maxWidth: '460px',
                    padding: '18px',
                    background: '#0f172a',
                    border: '1px solid rgba(148,163,184,0.25)',
                    borderRadius: '10px',
                  }}
                  onClick={(e) => e.stopPropagation()}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '12px' }}>
                    <h4 style={{ margin: 0, fontSize: '15px', color: '#f8fafc' }}>
                      {regModalMode === 'edit' ? 'Editar Valor do Registro' : 'Adicionar Valor ao Registro'}
                    </h4>
                    <button
                      type="button"
                      onClick={() => !regSaving && setRegModalOpen(false)}
                      style={{ background: 'transparent', border: 'none', color: '#94a3b8', cursor: 'pointer' }}
                    >
                      <X size={16} />
                    </button>
                  </div>
                  <div style={{ fontSize: '11.5px', color: '#94a3b8', marginBottom: '12px', wordBreak: 'break-all' }}>
                    {regHive}{regSubkey ? `\\${regSubkey}` : '\\'}
                  </div>
                  {regModalError && (
                    <div style={{ marginBottom: '10px', padding: '8px 10px', borderRadius: '6px', background: 'rgba(239,68,68,0.14)', color: '#fca5a5', fontSize: '12px' }}>
                      {regModalError}
                    </div>
                  )}
                  <form onSubmit={handleSetRegistry} style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
                    <div>
                      <label style={{ display: 'block', fontSize: '12px', color: '#cbd5e1', marginBottom: '4px' }}>Nome</label>
                      <input
                        type="text"
                        className="form-input"
                        value={newRegName}
                        onChange={(e) => setNewRegName(e.target.value)}
                        placeholder="Nome do valor"
                        disabled={regModalMode === 'edit' || regSaving}
                        required
                        style={{ width: '100%' }}
                      />
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: '12px', color: '#cbd5e1', marginBottom: '4px' }}>Tipo</label>
                      <select
                        className="form-input"
                        value={newRegType}
                        onChange={(e) => setNewRegType(e.target.value)}
                        disabled={regSaving}
                        style={{ width: '100%' }}
                      >
                        <option value="String">String</option>
                        <option value="DWord">DWord</option>
                        <option value="QWord">QWord</option>
                        <option value="ExpandString">ExpandString</option>
                      </select>
                    </div>
                    <div>
                      <label style={{ display: 'block', fontSize: '12px', color: '#cbd5e1', marginBottom: '4px' }}>Valor</label>
                      <input
                        type="text"
                        className="form-input"
                        value={newRegValue}
                        onChange={(e) => setNewRegValue(e.target.value)}
                        placeholder="Valor"
                        disabled={regSaving}
                        style={{ width: '100%' }}
                      />
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '6px' }}>
                      <button
                        type="button"
                        className="btn secondary-btn"
                        onClick={() => setRegModalOpen(false)}
                        disabled={regSaving}
                      >
                        Cancelar
                      </button>
                      <button type="submit" className="btn" disabled={regSaving}>
                        {regSaving ? 'Salvando...' : 'Salvar'}
                      </button>
                    </div>
                  </form>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Software */}
        {allowedTabs.some((t) => t.key === 'software') && mountedTabs.includes('software') && (
          <div style={{ display: activeTab === 'software' ? 'flex' : 'none', flexDirection: 'column', height: '100%', padding: '12px', gap: '10px', boxSizing: 'border-box' }}>
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
              <div style={{ position: 'relative', flex: 1 }}>
                <Search size={14} style={{ position: 'absolute', left: '10px', top: '50%', transform: 'translateY(-50%)', color: '#64748b' }} />
                <input
                  type="text"
                  className="form-input"
                  aria-label="Filtrar programas instalados"
                  value={softwareFilter}
                  onChange={(e) => {
                    setSoftwareFilter(e.target.value);
                    setSoftwarePage(1);
                  }}
                  placeholder="Filtrar programas instalados..."
                  style={{ width: '100%', paddingLeft: '32px' }}
                />
              </div>
              <button type="button" className="btn secondary-btn" onClick={loadSoftware} disabled={softwareBusy}>
                <RefreshCw size={14} /> {softwareBusy ? 'Carregando...' : 'Atualizar'}
              </button>
            </div>
            <div style={{ flex: 1, overflowY: 'auto', border: '1px solid rgba(255,255,255,0.08)', borderRadius: '8px' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12.5px' }}>
                <thead>
                  <tr style={{ textAlign: 'left', borderBottom: '1px solid rgba(255,255,255,0.1)' }}>
                    <th style={{ padding: '8px' }}>Software</th>
                    <th style={{ padding: '8px' }}>Versão</th>
                    <th style={{ padding: '8px' }}>Fabricante</th>
                    <th style={{ padding: '8px' }}>Instalado em</th>
                    <th style={{ padding: '8px', width: '120px', textAlign: 'right' }}>Ações</th>
                  </tr>
                </thead>
                <tbody>
                  {softwareError && (
                    <tr><td colSpan={5} style={{ padding: '1rem', textAlign: 'center', color: '#fca5a5' }}>{softwareError}</td></tr>
                  )}
                  {paginatedSoftware.map((sw, idx) => (
                    <tr key={idx} style={{ borderBottom: '1px solid rgba(255,255,255,0.05)' }}>
                      <td style={{ padding: '7px 8px', fontWeight: 500 }}>{sw.name}</td>
                      <td style={{ padding: '7px 8px', color: '#94a3b8' }}>{sw.version || '—'}</td>
                      <td style={{ padding: '7px 8px', color: '#94a3b8' }}>{sw.publisher || '—'}</td>
                      <td style={{ padding: '7px 8px', color: '#94a3b8' }}>{sw.install_date || '—'}</td>
                      <td style={{ padding: '7px 8px', textAlign: 'right' }}>
                        {sw.can_uninstall !== false && (
                          <button
                            type="button"
                            className="btn secondary-btn"
                            onClick={() => handleUninstallSoftware(sw)}
                            disabled={Boolean(uninstallingName)}
                            style={{ padding: '3px 9px', fontSize: '11.5px', color: '#fca5a5', borderColor: 'rgba(239,68,68,0.35)' }}
                          >
                            <Trash2 size={12} /> {uninstallingName === sw.name ? 'Desinstalando...' : 'Desinstalar'}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                  {softwareBusy && (
                    <tr><td colSpan={5} style={{ padding: '1rem', textAlign: 'center', color: '#94a3b8' }}>Carregando softwares...</td></tr>
                  )}
                  {!softwareBusy && !softwareError && filteredSoftware.length === 0 && (
                    <tr><td colSpan={5} style={{ padding: '1rem', textAlign: 'center', color: '#94a3b8' }}>Nenhum software encontrado.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
            {filteredSoftware.length > SOFTWARE_PAGE_SIZE && (
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '10px', flexWrap: 'wrap', fontSize: '12px', color: '#94a3b8' }}>
                <span>
                  Mostrando {(currentSoftwarePage - 1) * SOFTWARE_PAGE_SIZE + 1}–{Math.min(currentSoftwarePage * SOFTWARE_PAGE_SIZE, filteredSoftware.length)} de {filteredSoftware.length} aplicativos
                </span>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <button
                    type="button"
                    className="btn secondary-btn"
                    style={{ padding: '4px 10px', fontSize: '12px' }}
                    onClick={() => setSoftwarePage((p) => Math.max(1, p - 1))}
                    disabled={currentSoftwarePage <= 1}
                  >
                    Anterior
                  </button>
                  <span>Página {currentSoftwarePage} de {totalSoftwarePages}</span>
                  <button
                    type="button"
                    className="btn secondary-btn"
                    style={{ padding: '4px 10px', fontSize: '12px' }}
                    onClick={() => setSoftwarePage((p) => Math.min(totalSoftwarePages, p + 1))}
                    disabled={currentSoftwarePage >= totalSoftwarePages}
                  >
                    Próxima
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Console */}
        {allowedTabs.some((t) => t.key === 'console') && mountedTabs.includes('console') && (
          <div style={{ display: activeTab === 'console' ? 'flex' : 'none', flexDirection: 'column', height: '100%', padding: '12px', gap: '10px', boxSizing: 'border-box' }}>
            <div style={{ fontSize: '12px', color: '#94a3b8' }}>
              Console do Agente MeshCentral (ex: <code>help</code>, <code>info</code>, <code>netinfo</code>, <code>ps</code>)
            </div>
            <div style={{ flex: 1, overflowY: 'auto', background: '#0b1220', borderRadius: '8px', padding: '12px', fontFamily: 'monospace', fontSize: '12.5px', border: '1px solid rgba(255,255,255,0.08)' }}>
              {consoleLogs.length === 0 && (
                <div style={{ color: '#64748b' }}>Envie um comando para o console do agente MeshCentral.</div>
              )}
              {consoleLogs.map((item, idx) => (
                <div key={idx} style={{ marginBottom: '12px' }}>
                  <div style={{ color: '#a78bfa', fontWeight: 600 }}>{`mesh> ${item.cmd}`}</div>
                  <pre style={{ margin: '4px 0 0', whiteSpace: 'pre-wrap', wordBreak: 'break-word', color: item.error ? '#f87171' : '#e2e8f0' }}>
                    {item.output}
                  </pre>
                </div>
              ))}
            </div>
            <form onSubmit={handleRunConsole} style={{ display: 'flex', gap: '8px' }}>
              <input
                type="text"
                className="form-input"
                value={consoleCmd}
                onChange={(e) => setConsoleCmd(e.target.value)}
                placeholder="Digite um comando do agente MeshCentral (ex: help)..."
                disabled={consoleBusy}
                style={{ flex: 1, fontFamily: 'monospace' }}
              />
              <button type="submit" className="btn" disabled={consoleBusy}>
                <Send size={15} /> {consoleBusy ? 'Enviando...' : 'Enviar'}
              </button>
            </form>
          </div>
        )}
      </div>
    </div>
  );
}
