import { createContext, useContext } from 'react';

export const DEFAULT_PLUGIN_STATUS = {
  meshcentral: {
    enabled: false,
    configured: false,
    ultimo_teste_status: null,
  },
  meshcentral_permissions: [],
};

export const PluginContext = createContext({
  pluginStatus: DEFAULT_PLUGIN_STATUS,
  loadingPlugins: false,
  isMeshCentralEnabled: false,
  meshPermissions: [],
  hasMeshPermission: () => false,
  refreshPlugins: async () => {},
  resetPlugins: () => {},
});

export function usePlugins() {
  return useContext(PluginContext);
}
