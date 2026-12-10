import { useCallback, useEffect, useState } from 'react';
import { API } from '../config';
import { DEFAULT_PLUGIN_STATUS, PluginContext } from './pluginContextStore';

export function PluginProvider({ children }) {
  const [pluginStatus, setPluginStatus] = useState(DEFAULT_PLUGIN_STATUS);
  const [loadingPlugins, setLoadingPlugins] = useState(false);

  const refreshPlugins = useCallback(async () => {
    const token = localStorage.getItem('token');
    if (!token) {
      setPluginStatus(DEFAULT_PLUGIN_STATUS);
      return DEFAULT_PLUGIN_STATUS;
    }

    setLoadingPlugins(true);
    try {
      const res = await fetch(`${API}/api/plugins/status`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!res.ok) {
        return DEFAULT_PLUGIN_STATUS;
      }
      const data = await res.json();
      const nextStatus = {
        ...DEFAULT_PLUGIN_STATUS,
        ...(data || {}),
      };
      setPluginStatus(nextStatus);
      return nextStatus;
    } catch {
      return DEFAULT_PLUGIN_STATUS;
    } finally {
      setLoadingPlugins(false);
    }
  }, []);

  const resetPlugins = useCallback(() => {
    setPluginStatus(DEFAULT_PLUGIN_STATUS);
  }, []);

  useEffect(() => {
    const token = localStorage.getItem('token');
    if (!token) return;
    let active = true;
    fetch(`${API}/api/plugins/status`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then(res => (res.ok ? res.json() : null))
      .then(data => {
        if (active && data) {
          setPluginStatus({ ...DEFAULT_PLUGIN_STATUS, ...data });
        }
      })
      .catch(() => {});

    return () => {
      active = false;
    };
  }, []);

  const isMeshCentralEnabled = Boolean(pluginStatus?.meshcentral?.enabled);
  const meshPermissions = Array.isArray(pluginStatus?.meshcentral_permissions)
    ? pluginStatus.meshcentral_permissions
    : [];

  const hasMeshPermission = useCallback(
    (permKey) => {
      const role = localStorage.getItem('role') || '';
      if (role === 'Admin' || role === 'Administradores') return true;
      return meshPermissions.includes(permKey);
    },
    [meshPermissions]
  );

  return (
    <PluginContext.Provider
      value={{
        pluginStatus,
        loadingPlugins,
        isMeshCentralEnabled,
        meshPermissions,
        hasMeshPermission,
        refreshPlugins,
        resetPlugins,
      }}
    >
      {children}
    </PluginContext.Provider>
  );
}
