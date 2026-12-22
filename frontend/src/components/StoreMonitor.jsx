import { useState, useEffect, useCallback, useRef } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { Server, Monitor, Play, ArrowLeft, ChevronLeft, ChevronRight, X, WifiOff, AlertTriangle, RefreshCw,
         User, Clock, Cpu, MemoryStick, Network, HardDrive, Database, HelpCircle,
         MonitorPlay, Briefcase, Laptop } from 'lucide-react';
import { API as BASE_API } from '../config';
import { usePlugins } from '../context/pluginContextStore';

const API = `${BASE_API}/api`;

// ── Helpers ──────────────────────────────────────────────────────────────────
function formatUptime(s) {
  if (s == null) return null;
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h ${m}m`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

function formatRam(mb) {
  if (mb == null) return null;
  return mb >= 1024 ? `${(mb / 1024).toFixed(0)} GB` : `${mb} MB`;
}

function formatDbSize(mb, mdfMb, ldfMb) {
  if (mb == null) return null;
  const totalStr = mb >= 1024 ? `${(mb / 1024).toFixed(2)} GB` : `${mb} MB`;
  if (mdfMb != null && ldfMb != null) {
    const mdfStr = mdfMb >= 1024 ? `${(mdfMb / 1024).toFixed(2)} GB` : `${mdfMb} MB`;
    const ldfStr = ldfMb >= 1024 ? `${(ldfMb / 1024).toFixed(2)} GB` : `${ldfMb} MB`;
    return `${totalStr} (MDF: ${mdfStr} | LDF: ${ldfStr})`;
  }
  return totalStr;
}

function sqlVersionToYear(version) {
  if (!version) return 'SQL Server';
  const major = parseFloat(version.split('.').slice(0, 2).join('.'));
  if (major >= 16)   return 'SQL 2022';
  if (major >= 15)   return 'SQL 2019';
  if (major >= 14)   return 'SQL 2017';
  if (major >= 13)   return 'SQL 2016';
  if (major >= 12)   return 'SQL 2014';
  if (major >= 11)   return 'SQL 2012';
  if (major >= 10.5) return 'SQL 2008 R2';
  if (major >= 10)   return 'SQL 2008';
  if (major >= 9)    return 'SQL 2005';
  return 'SQL Server';
}

function sqlEditionShort(edition) {
  if (!edition) return null;
  return edition
    .replace(' with Advanced Services', '')
    .replace(' Edition', '')
    .replace(' (64-bit)', '')
    .replace(' (32-bit)', '')
    .trim();
}

function PcInfoChip({ icon, label, value, color }) {
  if (!value) return null;
  const accent = color || 'rgba(255,255,255,0.1)';
  return (
    <div style={{
      display: 'flex', flexDirection: 'column', gap: 2,
      background: 'rgba(255,255,255,0.04)', borderRadius: 7,
      padding: '5px 9px', border: `1px solid ${accent}`,
      minWidth: 0, flex: '1 1 auto',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 3, color: '#475569', fontSize: 9, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em' }}>
        <span style={{ color, display: 'flex' }}>{icon}</span> {label}
      </div>
      <div style={{ fontSize: 11, color: 'var(--text-muted)', fontWeight: 500, whiteSpace: 'normal', wordBreak: 'break-word' }}>
        {value}
      </div>
    </div>
  );
}

function WmiPanel({ pcData }) {
  if (!pcData) return null;

  if (pcData.status === 'offline') return (
    <div style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: '#475569' }}>
      <WifiOff size={12} /> Sem resposta na rede
    </div>
  );

  if (pcData.status === 'sem_wmi') return (
    <div style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: '#f59e0b' }}>
      <AlertTriangle size={12} /> Sem conexão SQL (ODBC) ativa no PC
    </div>
  );

  const sqlYear  = sqlVersionToYear(pcData.sql_version);
  const sqlShort = sqlEditionShort(pcData.sql_edition);

  const diskTotal = pcData.disco_total_gb;
  const diskFree = pcData.disco_livre_gb;
  const isExpress = pcData.sql_edition && pcData.sql_edition.toLowerCase().includes('express');
  const dbMdfMB = pcData.db_mdf_size_mb ?? pcData.db_size_mb ?? 0;
  const dbLdfMB = pcData.db_ldf_size_mb ?? 0;
  const dbMdfGB = dbMdfMB / 1024;
  const dbLdfGB = dbLdfMB / 1024;
  const isMdfLimitNear = isExpress && dbMdfGB > 8.5; // MDF perto do limite de 10GB
  const isLdfLarge = isExpress && dbLdfGB > 10.0; // LDF muito acumulado (> 10GB)

  const renderDiskSpace = () => {
    if (diskFree == null) return null;
    if (diskTotal == null) {
      return (
        <div style={{ gridColumn: '1 / -1' }}>
          <PcInfoChip 
            icon={<HardDrive size={10} />} 
            label="Espaço Livre" 
            value={`${diskFree} GB livres`} 
            color="#38bdf8" 
          />
        </div>
      );
    }
    const percentUsed = Math.round(((diskTotal - diskFree) / diskTotal) * 100);
    const freePercent = 100 - percentUsed;
    const barColor = freePercent < 10 ? '#ef4444' : freePercent < 15 ? '#f59e0b' : '#34d399';
    return (
      <div style={{
        gridColumn: '1 / -1',
        background: 'rgba(255,255,255,0.04)', borderRadius: 7,
        padding: '7px 9px', border: `1px solid rgba(255,255,255,0.08)`,
        display: 'flex', flexDirection: 'column', gap: 4
      }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 3, color: '#475569', fontSize: 9, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em' }}>
            <HardDrive size={10} color={barColor} /> Espaço em Disco
          </div>
          <span style={{ fontSize: 10, fontWeight: 600, color: freePercent < 12 ? barColor : '#94a3b8' }}>
            {diskFree} GB livres ({freePercent}%)
          </span>
        </div>
        <div style={{ width: '100%', height: 6, background: 'rgba(255,255,255,0.1)', borderRadius: 3, overflow: 'hidden', marginTop: 2 }}>
          <div style={{ width: `${percentUsed}%`, height: '100%', background: barColor, borderRadius: 3, transition: 'width 0.4s ease' }} />
        </div>
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 9, color: '#475569' }}>
          <span>{diskTotal - diskFree} GB Usados</span>
          <span>Total: {diskTotal} GB</span>
        </div>
      </div>
    );
  };

  const renderExpressLimitWarning = () => {
    if (!isMdfLimitNear && !isLdfLarge) return null;

    if (isMdfLimitNear) {
      const excedeu = dbMdfGB >= 10.0;
      return (
        <div style={{
          background: 'linear-gradient(135deg, rgba(239,68,68,0.2) 0%, rgba(220,38,38,0.3) 100%)',
          border: '1px solid rgba(239,68,68,0.45)',
          borderRadius: 8, padding: '10px 12px', marginBottom: 8,
          display: 'flex', flexDirection: 'column', gap: 3
        }}>
          <div style={{
            display: 'flex', alignItems: 'center', gap: 6,
            color: '#fca5a5', fontWeight: 700, fontSize: 11
          }}>
            <AlertTriangle size={14} color="#f87171" />
            {excedeu ? 'ALERTA EXPRESS EXCEDIDO:' : 'ALERTA EXPRESS PRÓXIMO:'} {dbMdfGB.toFixed(2)} GB / 10 GB (MDF de Dados)
          </div>
          <div style={{ fontSize: 10, color: '#fecaca' }}>
            {excedeu
              ? 'SQL Express excedeu o limite de 10GB de DADOS (MDF). Risco de travamento de escrita!'
              : 'SQL Express próximo do limite de 10GB de DADOS (MDF). Faça uma limpeza para evitar travamentos.'}
          </div>
        </div>
      );
    }

    // Se apenas o LDF estiver grande, exibe o alerta amarelo de manutenção (Logs)
    return (
      <div style={{
        background: 'linear-gradient(135deg, rgba(245,158,11,0.15) 0%, rgba(217,119,6,0.25) 100%)',
        border: '1px solid rgba(245,158,11,0.4)',
        borderRadius: 8, padding: '10px 12px', marginBottom: 8,
        display: 'flex', flexDirection: 'column', gap: 3
      }}>
        <div style={{
          display: 'flex', alignItems: 'center', gap: 6,
          color: '#fde047', fontWeight: 700, fontSize: 11
        }}>
          <AlertTriangle size={14} color="#fbbf24" />
          ALERTA LOGS (LDF) ACUMULADOS: {dbLdfGB.toFixed(2)} GB de Logs
        </div>
        <div style={{ fontSize: 10, color: '#fef08a' }}>
          O arquivo de log (LDF) está muito grande. Faça um encolhimento (Shrink) para liberar espaço no disco.
        </div>
      </div>
    );
  };

  return (
    <div style={{ marginTop: 10 }}>
      {renderExpressLimitWarning()}
      {/* Grid: CPU / RAM / IP / Uptime */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 5, marginBottom: 6 }}>
        <PcInfoChip icon={<Cpu size={10} />}        label="CPU"    value={pcData.cpu_nucleos ? `${pcData.cpu_nucleos} núcleos` : null} color="#fbbf24" />
        <PcInfoChip icon={<MemoryStick size={10} />} label="RAM"    value={formatRam(pcData.ram_total_mb)}                               color="#34d399" />
        <div style={{ gridColumn: '1 / -1' }}>
          <PcInfoChip icon={<Database size={10} />}    label="Banco de Dados"  value={formatDbSize(pcData.db_size_mb, pcData.db_mdf_size_mb, pcData.db_ldf_size_mb)}                              color="#f472b6" />
        </div>
        <PcInfoChip icon={<Clock size={10} />}       label="Uptime" value={formatUptime(pcData.uptime_segundos) ? `↑ ${formatUptime(pcData.uptime_segundos)}` : null} color="#a78bfa" />
        {pcData.os_version && (
          <div style={{ gridColumn: '1 / -1' }}>
            <PcInfoChip icon={<HardDrive size={10} />} label="Sistema" value={pcData.os_version} color="#94a3b8" />
          </div>
        )}
        {renderDiskSpace()}
      </div>
      {/* SQL Server badge */}
      {pcData.sql_version && (
        <div style={{
          display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap',
          background: 'rgba(99,102,241,0.08)', border: '1px solid rgba(99,102,241,0.2)',
          borderRadius: 7, padding: '5px 9px',
        }}>
          <Database size={11} color="#818cf8" />
          <span style={{ fontSize: 11, fontWeight: 700, color: '#818cf8' }}>{sqlYear}</span>
          {sqlShort && <span style={{ fontSize: 11, color: '#94a3b8' }}>{sqlShort}</span>}
          <span style={{ fontSize: 10, color: '#64748b', fontFamily: 'monospace' }}>{pcData.sql_version}</span>
          {pcData.sql_level && (
            <span style={{ fontSize: 10, color: '#64748b', background: 'rgba(99,102,241,0.15)', borderRadius: 4, padding: '1px 5px' }}>
              {pcData.sql_level}
            </span>
          )}
        </div>
      )}
    </div>
  );
}

// ── Componente Principal ──────────────────────────────────────────────────────
const MESH_REMOTE_PERMISSIONS = [
  'MESHCENTRAL_DESKTOP',
  'MESHCENTRAL_TERMINAL',
  'MESHCENTRAL_FILES',
  'MESHCENTRAL_REGISTRY',
  'MESHCENTRAL_SOFTWARE',
  'MESHCENTRAL_CONSOLE',
];

function MeshDeviceActions({ device, hasMeshPermission }) {
  if (!device) return null;
  const canAccessRemote = MESH_REMOTE_PERMISSIONS.some((permission) => hasMeshPermission(permission));
  if (!canAccessRemote) return null;

  const openRemoteWindow = () => {
    const url = `${window.location.origin}/remote/${device.id}`;
    const win = window.open(url, `operion_remote_${device.id}`, 'width=1360,height=860,resizable=yes,scrollbars=yes');
    if (win) {
      try {
        win.opener = null;
        win.focus();
      } catch {
        // Ignora erro caso a janela já esteja isolada pelo navegador
      }
    }
  };

  return (
    <button
      type="button"
      onClick={openRemoteWindow}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: '6px',
        padding: '6px 9px',
        background: 'rgba(129,140,248,0.14)',
        border: '1px solid rgba(129,140,248,0.35)',
        color: 'var(--text-main)',
        borderRadius: '8px',
        fontSize: '12px',
        whiteSpace: 'nowrap',
        cursor: 'pointer',
      }}
    >
      <MonitorPlay size={14} color="#818cf8" />
      Conexões remotas
    </button>
  );
}

function MeshExtraCard({ device, icon: IconComponent, hasMeshPermission }) {
  const isOnline = Boolean(device.online);
  return (
    <div className={`glass-panel pc-card ${isOnline ? 'pc-online' : 'pc-offline'}`}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
        <div style={{ display: 'flex', gap: '10px', alignItems: 'center', minWidth: 0 }}>
          <IconComponent size={24} color={isOnline ? '#818cf8' : '#94a3b8'} style={{ flexShrink: 0 }} />
          <div style={{ minWidth: 0 }}>
            <span style={{ fontWeight: 'bold', display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {device.name}
            </span>
            {device.ip && (
              <span style={{ fontSize: '11px', color: '#64748b' }}>{device.ip}</span>
            )}
          </div>
        </div>
        <span className={`status-badge status-${isOnline ? 'online' : 'offline'}`}>
          {isOnline ? 'ONLINE' : 'OFFLINE'}
        </span>
      </div>
      <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 8 }}>
        <MeshDeviceActions device={device} hasMeshPermission={hasMeshPermission} />
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginTop: 10 }}>
        {device.os_version && <PcInfoChip icon={<Monitor size={10} />} label="Sistema" value={device.os_version} color="#94a3b8" />}
        {device.ram_total_mb && <PcInfoChip icon={<MemoryStick size={10} />} label="RAM" value={formatRam(device.ram_total_mb)} color="#a78bfa" />}
        {device.uptime_segundos != null && <PcInfoChip icon={<Clock size={10} />} label="Uptime" value={formatUptime(device.uptime_segundos)} color="#34d399" />}
      </div>
    </div>
  );
}

export default function StoreMonitor() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { isMeshCentralEnabled, hasMeshPermission } = usePlugins();

  const [status, setStatus] = useState(null);
  const [lojas, setLojas] = useState([]);
  const [scripts, setScripts] = useState([]);
  const [gruposAbertos, setGruposAbertos] = useState({});
  const [pcMap, setPcMap] = useState({});
  const [meshDevices, setMeshDevices] = useState([]);
  const [wmiScanning, setWmiScanning] = useState(false);

  const [executando, setExecutando] = useState(false);
  const [modalAberto, setModalAberto] = useState(false);
  const [scriptSelecionado, setScriptSelecionado] = useState(null);
  const [alvo, setAlvo] = useState('AMBOS');
  const [caixaId, setCaixaId] = useState('');

  const [monitoramentoAberto, setMonitoramentoAberto] = useState(false);
  const [jobStatus, setJobStatus] = useState(null);

  // Refs para controlar intervals sem causar re-renders
  const autoScanIntervalRef = useRef(null);
  const pollRef = useRef(null);
  const isScanningRef = useRef(false); // flag de controle sem re-render

  const token = localStorage.getItem('token');
  const headers = { Authorization: `Bearer ${token}` };

  // ── Busca dispositivos MeshCentral vinculados à loja (grupo LOJA_NUMERO) ──
  const fetchMeshDevices = useCallback(async () => {
    if (!isMeshCentralEnabled) {
      setMeshDevices([]);
      return;
    }
    try {
      const res = await fetch(`${API}/meshcentral/lojas/${id}/devices`, { headers });
      if (!res.ok) return;
      const data = await res.json();
      setMeshDevices(Array.isArray(data) ? data : []);
    } catch {}
  }, [id, token, isMeshCentralEnabled]);

  // ── Busca dados WMI já salvos no banco ──
  const fetchWmiData = useCallback(async () => {
    try {
      const res = await fetch(`${API}/agentes/${id}`, { headers });
      if (!res.ok) return;
      const data = await res.json();
      const map = {};
      for (const snap of data) {
        map[snap.tipo === 'SERVIDOR' ? 'SERVIDOR' : `PDV_${snap.caixa_id}`] = snap;
      }
      setPcMap(map);
    } catch {}
  }, [id, token]);

  // ── Dispara scan WMI (protegido contra chamadas duplas) ──
  const handleWmiScan = useCallback(async () => {
    if (isScanningRef.current) return; // já está rodando, ignora
    isScanningRef.current = true;
    setWmiScanning(true);

    if (isMeshCentralEnabled) {
      if (hasMeshPermission('MESHCENTRAL_CLASSIFICAR')) {
        fetch(`${API}/meshcentral/sync`, { method: 'POST', headers })
          .catch(() => {})
          .finally(() => {
            fetchMeshDevices();
          });
      } else {
        fetchMeshDevices();
      }
    }

    try {
      const res = await fetch(`${API}/agentes/scan/${id}`, { method: 'POST', headers });
      if (!res.ok) throw new Error('Erro ao iniciar scan');

      // Para poll anterior se existir
      clearInterval(pollRef.current);

      // Poll a cada 2s para saber quando terminou
      pollRef.current = setInterval(async () => {
        try {
          const r = await fetch(`${API}/agentes/scan/${id}/status`, { headers });
          const d = await r.json();
          if (!d.scan_em_andamento) {
            clearInterval(pollRef.current);
            isScanningRef.current = false;
            setWmiScanning(false);
            fetchWmiData(); // Atualiza os cards com os novos dados
            fetchAuditStatus(); // Atualiza as flags de auditoria
            fetchMeshDevices();
          }
        } catch {
          clearInterval(pollRef.current);
          isScanningRef.current = false;
          setWmiScanning(false);
        }
      }, 2000);

    } catch {
      isScanningRef.current = false;
      setWmiScanning(false);
    }
  }, [id, token, isMeshCentralEnabled, hasMeshPermission, fetchWmiData, fetchMeshDevices]);

  // ── Carrega dados estáticos (audit + scripts) ──
  const fetchAuditStatus = useCallback(() => {
    fetch(`${API}/lojas/${id}/status`, { 
      headers: { ...headers, 'Cache-Control': 'no-cache, no-store, must-revalidate', 'Pragma': 'no-cache', 'Expires': '0' } 
    })
      .then(r => r.json())
      .then(data => {
        console.log("Status de Auditoria recebido do backend:", data);
        setStatus(data);
      })
      .catch(console.error);
  }, [id, token]);

  useEffect(() => {
    fetch(`${API}/lojas/`, { headers })
      .then(r => r.json())
      .then(data => setLojas(Array.isArray(data) ? [...data].sort((a, b) => Number(a.id) - Number(b.id)) : []))
      .catch(() => setLojas([]));

    fetchAuditStatus();

    fetch(`${API}/scripts/?apenas_publicados=true`, { headers })
      .then(r => r.json()).then(setScripts).catch(console.error);

    fetchWmiData(); // Mostra dados do último scan salvo enquanto o novo escaneia
    fetchMeshDevices();
  }, [id, fetchAuditStatus, fetchMeshDevices]);

  // ── Auto-scan: dispara ao abrir e repete a cada 90s (pausa com aba oculta) ──
  useEffect(() => {
    handleWmiScan(); // Scan imediato ao entrar

    autoScanIntervalRef.current = setInterval(() => {
      if (document.hidden) return;
      handleWmiScan(); // Repetição a cada 90s
    }, 90000);

    // Cleanup: para tudo ao sair da tela
    return () => {
      clearInterval(autoScanIntervalRef.current);
      clearInterval(pollRef.current);
    };
  }, [handleWmiScan]);

  // ── Execução de scripts ──
  const abrirModal = (script) => {
    setScriptSelecionado(script);
    setAlvo(script.alvo_fixo || 'AMBOS');
    setCaixaId('');
    setModalAberto(true);
  };

  const handleExecute = async (e) => {
    e.preventDefault();
    setExecutando(true);
    const payload = {
      script_id: scriptSelecionado.id,
      loja_id: id,
      alvo,
      parametros: (alvo === 'PDV_ESPECIFICO' || (scriptSelecionado.parametros_exigidos || []).includes('caixa')) 
                  ? { caixa: caixaId } 
                  : {}
    };
    try {
      const res = await fetch(`${API}/execucoes/`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...headers },
        body: JSON.stringify(payload)
      });
      if (res.ok) {
        const data = await res.json();
        setModalAberto(false);
        setJobStatus(null);
        setMonitoramentoAberto(true);
        iniciarPolling(data.job_id);
      } else {
        alert('Erro ao executar script.');
      }
    } catch {
      alert('Erro de conexão');
    } finally {
      setExecutando(false);
    }
  };

  const iniciarPolling = (idJob) => {
    const intervalo = setInterval(async () => {
      try {
        const res = await fetch(`${API}/execucoes/${idJob}/status`, { headers });
        if (res.ok) {
          const data = await res.json();
          setJobStatus(data);
          if (data.status === 'concluido' || data.status === 'erro') {
            clearInterval(intervalo);
            if (data.status === 'concluido') {
              fetchAuditStatus(); // Reavalia as regras de auditoria para atualizar as flags
            }
          }
        }
      } catch {}
    }, 1000);
  };

  const indiceLojaAtual = lojas.findIndex(loja => String(loja.id) === String(id));
  const lojaAnterior = indiceLojaAtual > 0 ? lojas[indiceLojaAtual - 1] : null;
  const proximaLoja = indiceLojaAtual >= 0 && indiceLojaAtual < lojas.length - 1
    ? lojas[indiceLojaAtual + 1]
    : null;

  const navegarParaLoja = (loja) => {
    if (!loja) return;
    setStatus(null);
    setPcMap({});
    setMeshDevices([]);
    navigate(`/loja/${loja.id}`);
  };

  // ── Loading ──
  if (!status) return (
    <div style={{ textAlign: 'center', padding: '5rem', color: 'var(--text-muted)' }}>
      <Monitor size={48} color="#64748b" style={{ marginBottom: '1rem' }} />
      <h3>Conectando na Loja {id}...</h3>
      <p>Consultando o Servidor e todos os Caixas via SQL Server para validar os padrões de auditoria.</p>
      <p style={{ fontSize: '2rem' }}>⏳</p>
    </div>
  );

  return (
    <div>
      {/* ── Header ── */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '2rem', gap: '12px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '1rem', minWidth: 0 }}>
          <button
            className="store-back-button"
            type="button"
            onClick={() => navigate('/dashboard')}
            aria-label="Voltar para o painel de lojas"
            title="Voltar para o painel de lojas"
          >
            <ArrowLeft size={19} strokeWidth={2.5} />
          </button>
          <h2 style={{ margin: 0, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>Monitoramento: Loja {id}</h2>
        </div>

        <div className="store-header-actions">
          <div className="store-navigation" aria-label="Navegação entre lojas">
            <button
              className="store-nav-button"
              type="button"
              onClick={() => navegarParaLoja(lojaAnterior)}
              disabled={!lojaAnterior}
              aria-label={lojaAnterior ? `Ir para a loja ${lojaAnterior.id}` : 'Não há loja anterior'}
              title={lojaAnterior ? `Loja anterior: ${lojaAnterior.id}` : 'Não há loja anterior'}
            >
              <ChevronLeft size={19} strokeWidth={2.5} />
            </button>
            <span className="store-navigation-label">Navegar</span>
            <button
              className="store-nav-button"
              type="button"
              onClick={() => navegarParaLoja(proximaLoja)}
              disabled={!proximaLoja}
              aria-label={proximaLoja ? `Ir para a loja ${proximaLoja.id}` : 'Não há próxima loja'}
              title={proximaLoja ? `Próxima loja: ${proximaLoja.id}` : 'Não há próxima loja'}
            >
              <ChevronRight size={19} strokeWidth={2.5} />
            </button>
          </div>

          {/* Botão de atualização manual + indicador de scan automático */}
          <button
            className="store-refresh-button"
            onClick={handleWmiScan}
            disabled={wmiScanning}
          >
            <RefreshCw size={14} style={{ animation: wmiScanning ? 'spin 1.2s linear infinite' : 'none' }} />
            {wmiScanning ? 'Escaneando PCs...' : 'Atualizar PCs'}
          </button>
        </div>
      </div>

      {/* ── Ações (Scripts) ── */}
      <h3 style={{ borderBottom: '1px solid rgba(255,255,255,0.1)', paddingBottom: '10px' }}>Ações Disponíveis</h3>
      {!(localStorage.getItem('permissions') || '').includes('EXECUTAR_SCRIPT') ? (
        <div style={{
          padding: '12px 16px',
          background: 'rgba(239, 68, 68, 0.08)',
          border: '1px solid rgba(239, 68, 68, 0.25)',
          borderRadius: '8px',
          color: '#f87171',
          fontSize: '13px',
          marginBottom: '2rem'
        }}>
          🔒 Modo Leitura: Execuções de scripts no banco de dados estão restritas a TI e Suporte N2.
        </div>
      ) : (
        <div className="store-script-groups">
          {Object.entries(scripts.reduce((grupos, script) => {
            const nomeGrupo = script.grupo || 'Sem grupo';
            (grupos[nomeGrupo] ||= []).push(script);
            return grupos;
          }, {})).map(([nomeGrupo, scriptsDoGrupo]) => (
            <section className="store-script-group" key={nomeGrupo}>
              <button type="button" className="script-group-header" onClick={() => setGruposAbertos(prev => ({ ...prev, [nomeGrupo]: !prev[nomeGrupo] }))}>
                <span>{gruposAbertos[nomeGrupo] ? '▾' : '▸'} {nomeGrupo}</span><span>{scriptsDoGrupo.length}</span>
              </button>
              {gruposAbertos[nomeGrupo] && <div className="store-script-buttons">
                {scriptsDoGrupo.map(s => (
                  <button key={s.id} className="btn" onClick={() => abrirModal(s)}>
                    <Play size={18} /> {s.nome}
                  </button>
                ))}
              </div>}
            </section>
          ))}
          {scripts.length === 0 && <span style={{ color: 'var(--text-muted)' }}>Nenhum script publicado pelo Admin.</span>}
        </div>
      )}

      {/* ── 1. Servidor ── */}
      {(() => {
        const meshServidores = meshDevices.filter(d => d.tipo === 'SERVIDOR');
        const mainMeshServer = meshServidores[0] || null;
        const extraMeshServers = meshServidores.slice(1);
        const meshPdvs = meshDevices.filter(d => d.tipo === 'PDV');
        const matchedPdvIds = new Set();
        const meshBalcoes = meshDevices.filter(d => d.tipo === 'BALCAO');
        const meshGerencia = meshDevices.filter(d => d.tipo === 'GERENCIA');

        return (
          <>
            <h3 style={{ borderBottom: '1px solid rgba(255,255,255,0.1)', paddingBottom: '10px' }}>Servidor</h3>
            <div className="pc-grid" style={{ marginBottom: '2rem' }}>
              <div className={`glass-panel pc-card ${status.servidor.status === 'online' ? 'pc-online' : 'pc-offline'}`}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                  <div style={{ display: 'flex', gap: '10px', alignItems: 'center' }}>
                    <Server size={24} color={status.servidor.status === 'online' ? '#34d399' : '#94a3b8'} />
                    <div>
                      <span style={{ fontWeight: 'bold', display: 'block' }}>
                        {pcMap['SERVIDOR']?.hostname || mainMeshServer?.name || 'Servidor Principal'}
                      </span>
                      {(pcMap['SERVIDOR']?.ip_local || pcMap['SERVIDOR']?.ip || mainMeshServer?.ip) && (
                        <span style={{ fontSize: '11px', color: '#64748b' }}>
                          {pcMap['SERVIDOR']?.ip_local || pcMap['SERVIDOR']?.ip || mainMeshServer?.ip}
                        </span>
                      )}
                    </div>
                  </div>
                  <span className={`status-badge status-${status.servidor.status}`}>
                    {status.servidor.status.toUpperCase()}
                  </span>
                </div>
                {isMeshCentralEnabled && mainMeshServer && (
                  <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 8 }}>
                    <MeshDeviceActions device={mainMeshServer} hasMeshPermission={hasMeshPermission} />
                  </div>
                )}

                <div className="tag-list" style={{ marginTop: '10px' }}>
                  {status.servidor.parametros?.map((p, idx) => (
                    <span key={idx} className="tag tooltip-container" style={{ background: 'rgba(52,211,153,0.2)', color: '#34d399', cursor: 'help', display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
                      <span>✅ {typeof p === 'object' ? p.nome : p}</span>
                      <HelpCircle size={14} style={{ opacity: 0.7 }} />
                      {typeof p === 'object' && p.tooltip && <span className="tooltip-text">{p.tooltip}</span>}
                    </span>
                  ))}
                  {status.servidor.erros?.map((e, idx) => (
                    <span key={idx} className="tag tooltip-container" style={{ background: 'rgba(239,68,68,0.2)', color: '#ef4444', cursor: 'help', display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
                      <span>❌ {typeof e === 'object' ? e.nome : e}</span>
                      <HelpCircle size={14} style={{ opacity: 0.7 }} />
                      {typeof e === 'object' && e.tooltip && <span className="tooltip-text">{e.tooltip}</span>}
                    </span>
                  ))}
                </div>

                <WmiPanel pcData={pcMap['SERVIDOR']} />
              </div>

              {isMeshCentralEnabled && extraMeshServers.map((dev) => (
                <MeshExtraCard
                  key={dev.id}
                  device={dev}
                  icon={Server}
                  hasMeshPermission={hasMeshPermission}
                />
              ))}
            </div>

            {/* ── 2. Caixas (PDVs) ── */}
            <h3 style={{ borderBottom: '1px solid rgba(255,255,255,0.1)', paddingBottom: '10px' }}>Caixas (PDVs)</h3>
            <div className="pc-grid" style={{ marginBottom: '2rem' }}>
              {status.pdvs.map(pdv => {
                const pcData = pcMap[`PDV_${pdv.id}`];
                const matchingMeshPdvs = meshPdvs.filter(d => Number(d.caixa_id) === Number(pdv.id));
                const meshPdv = matchingMeshPdvs.find(d => d.online) || matchingMeshPdvs[0];
                matchingMeshPdvs.forEach(d => matchedPdvIds.add(d.id));
                const pdvIp = pcData?.ip_local || pcData?.ip || meshPdv?.ip;

                return (
                  <div key={pdv.id} className={`glass-panel pc-card ${pdv.status === 'online' ? 'pc-online' : 'pc-offline'}`}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                      <div style={{ display: 'flex', gap: '10px', alignItems: 'center' }}>
                        <Monitor size={24} color={pdv.status === 'online' ? '#818cf8' : '#94a3b8'} />
                        <div>
                          <span style={{ fontWeight: 'bold', display: 'block' }}>
                            {pcData?.hostname || meshPdv?.name || `PDV ${String(pdv.id).padStart(2, '0')}`}
                          </span>
                          {pdvIp && (
                            <span style={{ fontSize: '11px', color: '#64748b' }}>
                              {pdvIp}
                            </span>
                          )}
                        </div>
                      </div>
                      <span className={`status-badge status-${pdv.status}`}>
                        {pdv.status.toUpperCase()}
                      </span>
                    </div>
                    {isMeshCentralEnabled && meshPdv && (
                      <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 8 }}>
                        <MeshDeviceActions device={meshPdv} hasMeshPermission={hasMeshPermission} />
                      </div>
                    )}

                    {pdv.status === 'offline' && !pcData && (
                      <p style={{ fontSize: '0.8rem', color: 'var(--text-muted)', margin: '5px 0 0 0' }}>
                        Computador inativo ou sem rede
                      </p>
                    )}

                    {(pdv.parametros?.length > 0 || pdv.erros?.length > 0) && (
                      <div className="tag-list" style={{ marginTop: '10px' }}>
                        {pdv.parametros?.map((p, idx) => (
                          <span key={idx} className="tag tooltip-container" style={{ background: 'rgba(52,211,153,0.2)', color: '#34d399', cursor: 'help', display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
                            <span>✅ {typeof p === 'object' ? p.nome : p}</span>
                            <HelpCircle size={14} style={{ opacity: 0.7 }} />
                            {typeof p === 'object' && p.tooltip && <span className="tooltip-text">{p.tooltip}</span>}
                          </span>
                        ))}
                        {pdv.erros?.map((e, idx) => (
                          <span key={idx} className="tag tooltip-container" style={{ background: 'rgba(239,68,68,0.2)', color: '#ef4444', cursor: 'help', display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
                            <span>❌ {typeof e === 'object' ? e.nome : e}</span>
                            <HelpCircle size={14} style={{ opacity: 0.7 }} />
                            {typeof e === 'object' && e.tooltip && <span className="tooltip-text">{e.tooltip}</span>}
                          </span>
                        ))}
                      </div>
                    )}

                    <WmiPanel pcData={pcData} />
                  </div>
                );
              })}

              {isMeshCentralEnabled && meshPdvs
                .filter(d => !matchedPdvIds.has(d.id))
                .map((dev) => (
                  <MeshExtraCard
                    key={dev.id}
                    device={dev}
                    icon={Monitor}
                    hasMeshPermission={hasMeshPermission}
                  />
                ))}
            </div>

            {/* ── 3. Balcões ── */}
            <h3 style={{ borderBottom: '1px solid rgba(255,255,255,0.1)', paddingBottom: '10px' }}>Balcões</h3>
            {meshBalcoes.length === 0 ? (
              <p style={{ color: 'var(--text-muted)', fontSize: '0.88rem', marginBottom: '2rem' }}>
                Nenhum equipamento classificado em Balcões para esta loja.
              </p>
            ) : (
              <div className="pc-grid" style={{ marginBottom: '2rem' }}>
                {meshBalcoes.map((dev) => (
                  <MeshExtraCard
                    key={dev.id}
                    device={dev}
                    icon={Laptop}
                    hasMeshPermission={hasMeshPermission}
                  />
                ))}
              </div>
            )}

            {/* ── 4. Gerência ── */}
            <h3 style={{ borderBottom: '1px solid rgba(255,255,255,0.1)', paddingBottom: '10px' }}>Gerência</h3>
            {meshGerencia.length === 0 ? (
              <p style={{ color: 'var(--text-muted)', fontSize: '0.88rem', marginBottom: '2rem' }}>
                Nenhum equipamento classificado em Gerência para esta loja.
              </p>
            ) : (
              <div className="pc-grid" style={{ marginBottom: '2rem' }}>
                {meshGerencia.map((dev) => (
                  <MeshExtraCard
                    key={dev.id}
                    device={dev}
                    icon={Briefcase}
                    hasMeshPermission={hasMeshPermission}
                  />
                ))}
              </div>
            )}
          </>
        );
      })()}

      {/* ── MODAL DE EXECUÇÃO ── */}
      {modalAberto && (
        <div style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, background: 'rgba(0,0,0,0.7)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000 }}>
          <div className="glass-panel modal-panel" style={{ padding: '2rem', width: '450px', position: 'relative' }}>
            <button onClick={() => setModalAberto(false)} style={{ position: 'absolute', top: '15px', right: '15px', background: 'transparent', border: 'none', color: 'white', cursor: 'pointer' }}>
              <X size={20} />
            </button>
            <h3 style={{ marginTop: 0 }}>Executar: {scriptSelecionado?.nome}</h3>
            <p style={{ color: 'var(--text-muted)', fontSize: '0.9rem', marginBottom: '1.5rem' }}>{scriptSelecionado?.descricao}</p>

            <form onSubmit={handleExecute}>
              <div style={{ marginBottom: '1rem' }}>
                <label style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span>Onde deseja rodar este script?</span>
                  {scriptSelecionado?.alvo_fixo && (
                    <span style={{ fontSize: '10px', color: '#fbbf24', display: 'flex', alignItems: 'center', gap: '3px', fontWeight: 600 }}>
                      🔒 Alvo Fixo
                    </span>
                  )}
                </label>
                <select 
                  value={alvo} 
                  disabled={!!scriptSelecionado?.alvo_fixo}
                  onChange={e => setAlvo(e.target.value)} 
                  style={{ 
                    width: '100%', 
                    padding: '10px', 
                    marginTop: '5px', 
                    background: 'var(--input-bg)',
                    color: scriptSelecionado?.alvo_fixo ? 'var(--text-muted)' : 'var(--input-text)',
                    border: '1px solid var(--border)',
                    borderRadius: '6px',
                    cursor: scriptSelecionado?.alvo_fixo ? 'not-allowed' : 'pointer'
                  }}
                >
                  {scriptSelecionado?.alvo_fixo ? (
                    <option value={scriptSelecionado.alvo_fixo}>
                      {scriptSelecionado.alvo_fixo === 'SERVIDOR' && 'Apenas no Servidor da Loja'}
                      {scriptSelecionado.alvo_fixo === 'TODOS_PDVS' && 'Apenas em Todos os Caixas'}
                      {scriptSelecionado.alvo_fixo === 'SERVIDOR_PDV' && 'No Servidor direcionado ao Banco PDV'}
                      {scriptSelecionado.alvo_fixo === 'AMBOS' && 'Todos os PCs (Servidor e Caixas)'}
                      {scriptSelecionado.alvo_fixo === 'PDV_ESPECIFICO' && 'Apenas em um Caixa Específico'}
                    </option>
                  ) : (
                    <>
                      <option value="AMBOS">Em Todos os PCs (Servidor e Todos os Caixas)</option>
                      <option value="TODOS_PDVS">Apenas em Todos os Caixas</option>
                      <option value="SERVIDOR">Apenas no Servidor</option>
                      <option value="PDV_ESPECIFICO">Apenas em um Caixa Específico</option>
                    </>
                  )}
                </select>
              </div>

              {alvo === 'PDV_ESPECIFICO' && (
                <div style={{ marginBottom: '1.5rem' }}>
                  <label>Número do Caixa</label>
                  <input type="number" required value={caixaId} onChange={e => setCaixaId(e.target.value)} style={{ width: '100%', padding: '10px', marginTop: '5px', background: 'var(--input-bg)', color: 'var(--input-text)', border: '1px solid var(--border)', borderRadius: '6px' }} placeholder="Ex: 1" />
                </div>
              )}

              {scriptSelecionado?.parametros_exigidos.includes('caixa') && alvo !== 'PDV_ESPECIFICO' && (
                <div style={{ marginBottom: '1.5rem', padding: '10px', background: 'rgba(245,158,11,0.2)', color: '#f59e0b', borderRadius: '6px', fontSize: '0.85rem' }}>
                  Atenção: Este script exige um número de Caixa. Selecione "Caixa Específico" no Alvo.
                </div>
              )}

              <button type="submit" className="btn" disabled={executando} style={{ width: '100%', justifyContent: 'center', background: '#34d399' }}>
                {executando ? 'Iniciando Robô...' : 'Confirmar e Disparar Script'}
              </button>
            </form>
          </div>
        </div>
      )}

      {/* ── MODAL RADAR AO VIVO ── */}
      {monitoramentoAberto && (
        <div style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, background: 'rgba(0,0,0,0.85)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000 }}>
          <div className="glass-panel modal-panel" style={{ padding: '2rem', width: '500px', position: 'relative' }}>
            <h3 style={{ marginTop: 0, borderBottom: '1px solid rgba(255,255,255,0.1)', paddingBottom: '10px', display: 'flex', alignItems: 'center', gap: '10px' }}>
              <Monitor size={20} color="#60a5fa" /> Radar de Execução Ao Vivo
            </h3>

            {jobStatus ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '15px', marginTop: '20px' }}>
                {jobStatus.etapas.map((etapa, idx) => {
                  const isOffline = etapa.status === 'erro' && etapa.detalhe &&
                    (etapa.detalhe.toLowerCase().includes('offline') || etapa.detalhe.toLowerCase().includes('porta 1433'));
                  const borderColor = etapa.status === 'rodando' ? '#f59e0b'
                    : etapa.status === 'sucesso' ? '#34d399'
                    : isOffline ? '#f97316'
                    : etapa.status === 'erro' ? '#ef4444'
                    : 'transparent';
                  return (
                    <div key={idx} style={{
                      background: 'rgba(0,0,0,0.3)', padding: '12px', borderRadius: '8px',
                      borderLeft: `3px solid ${borderColor}`,
                      display: 'flex', flexDirection: 'column', gap: '6px'
                    }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', width: '100%' }}>
                        <span style={{ fontWeight: 500 }}>{etapa.nome}</span>
                        <span>
                          {etapa.status === 'pendente' && <span style={{ color: 'var(--text-muted)' }}>Aguardando...</span>}
                          {etapa.status === 'rodando' && <span style={{ color: '#f59e0b' }}>⏳ Conectando</span>}
                          {etapa.status === 'sucesso' && <span style={{ color: '#34d399' }}>✅ Finalizado</span>}
                          {etapa.status === 'erro' && isOffline && (
                            <span style={{ color: '#f97316', display: 'flex', alignItems: 'center', gap: '4px' }}>
                              <WifiOff size={14} /> Offline
                            </span>
                          )}
                          {etapa.status === 'erro' && !isOffline && <span style={{ color: '#ef4444' }}>❌ Falha</span>}
                        </span>
                      </div>
                      {etapa.status === 'erro' && etapa.detalhe && (
                        <div style={{
                          fontSize: '11px',
                          color: isOffline ? '#fed7aa' : '#fca5a5',
                          background: isOffline ? 'rgba(249,115,22,0.1)' : 'rgba(239,68,68,0.1)',
                          borderRadius: '4px', padding: '6px 8px', fontFamily: 'monospace',
                          wordBreak: 'break-all', maxHeight: '80px', overflowY: 'auto'
                        }}>
                          {etapa.detalhe}
                        </div>
                      )}
                    </div>
                  );
                })}


                {jobStatus.status === 'concluido' && (
                  <div style={{ marginTop: '20px', textAlign: 'center', color: '#34d399', fontWeight: 'bold', fontSize: '1.1rem' }}>
                    🎉 Missão Cumprida! Script executado em todos os alvos.
                  </div>
                )}
                {jobStatus.status === 'erro' && (
                  <div style={{ marginTop: '20px', textAlign: 'center', color: '#ef4444', fontWeight: 'bold', fontSize: '1.1rem' }}>
                    ⚠️ A Execução encontrou um erro grave.
                  </div>
                )}
                {(jobStatus.status === 'concluido' || jobStatus.status === 'erro') && (
                  <button className="btn" onClick={() => setMonitoramentoAberto(false)} style={{ marginTop: '20px', justifyContent: 'center', background: '#475569', width: '100%' }}>
                    Fechar Radar
                  </button>
                )}
              </div>
            ) : (
              <div style={{ textAlign: 'center', padding: '40px 20px', color: 'var(--text-muted)' }}>
                <p>Acordando o robô na Retaguarda...</p>
                <p style={{ fontSize: '2rem' }}>⏳</p>
              </div>
            )}
          </div>
        </div>
      )}

      <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}
