import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import App from './App';

function createFetchMock({ initialEnabled = false } = {}) {
  let savedConfig = {
    plugin_key: 'meshcentral',
    nome: 'MeshCentral',
    habilitado: initialEnabled,
    configured: initialEnabled,
    server_url: initialEnabled ? 'https://mesh.empresa.local' : '',
    domain: '',
    username: initialEnabled ? 'admin' : '',
    has_password: initialEnabled,
    has_login_token: false,
    verify_ssl: true,
    ultimo_teste_status: null,
    ultimo_teste_mensagem: null,
    ultimo_teste_em: null,
    atualizado_por: null,
  };

  return vi.fn(async (url, options = {}) => {
    const method = (options.method || 'GET').toUpperCase();

    if (String(url).includes('/api/plugins/status')) {
      return new Response(
        JSON.stringify({
          meshcentral: {
            enabled: savedConfig.habilitado,
            configured: savedConfig.configured,
            ultimo_teste_status: savedConfig.ultimo_teste_status,
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }

    if (String(url).includes('/api/plugins/meshcentral/test') && method === 'POST') {
      return new Response(
        JSON.stringify({
          connected: true,
          message: 'Conexão com o servidor MeshCentral autenticada com sucesso!',
          server_info: {
            server_name: 'MeshCentral-Test',
            server_version: '1.1.30',
            connected_user: 'meshadmin',
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }

    if (String(url).includes('/api/plugins/meshcentral') && method === 'GET') {
      return new Response(JSON.stringify(savedConfig), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }

    if (String(url).includes('/api/plugins/meshcentral') && method === 'PUT') {
      const body = JSON.parse(options.body || '{}');
      savedConfig = {
        ...savedConfig,
        habilitado: Boolean(body.habilitado),
        configured: Boolean(body.server_url && (body.username || body.login_token || savedConfig.has_password)),
        server_url: body.server_url || '',
        domain: body.domain || '',
        username: body.username || '',
        has_password: Boolean(body.password) || (savedConfig.has_password && !body.clear_password),
        has_login_token: Boolean(body.login_token) || (savedConfig.has_login_token && !body.clear_login_token),
        verify_ssl: body.verify_ssl ?? true,
      };
      return new Response(JSON.stringify(savedConfig), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }

    if (String(url).includes('/api/lojas/')) {
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }

    return new Response(JSON.stringify({}), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
}

describe('Plugins e MeshCentral', () => {
  const originalFetch = window.fetch;

  beforeEach(() => {
    localStorage.clear();
    window.history.pushState({}, '', '/dashboard');
  });

  afterEach(() => {
    window.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it('oculta a aba Plugins e bloqueia rota /plugins para usuários não-administradores', async () => {
    localStorage.setItem('token', 'fake-suporte-token');
    localStorage.setItem('role', 'Suporte N1');
    localStorage.setItem('permissions', 'VER_DASHBOARD,GERENCIAR_EQUIPE');
    window.fetch = createFetchMock();
    window.history.pushState({}, '', '/plugins');

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('Selecione uma Loja')).toBeInTheDocument();
    });
    expect(screen.queryByRole('link', { name: /plugins/i })).not.toBeInTheDocument();
  });

  it('exibe aba Plugins para Administradores, permite configurar MeshCentral e altera estado do app ao habilitar', async () => {
    localStorage.setItem('token', 'fake-admin-token');
    localStorage.setItem('role', 'Administradores');
    localStorage.setItem('permissions', 'VER_DASHBOARD,GERENCIAR_EQUIPE');
    window.fetch = createFetchMock({ initialEnabled: false });
    window.history.pushState({}, '', '/plugins');

    render(<App />);

    expect(await screen.findByRole('link', { name: /plugins/i })).toBeInTheDocument();
    expect(await screen.findByText('Plugins do Operion')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /meshcentral/i })).toBeInTheDocument();

    const urlInput = await screen.findByLabelText(/url do servidor meshcentral/i);
    const userInput = screen.getByLabelText(/^usuário$/i);
    const pwdInput = screen.getByLabelText(/^senha$/i);
    const enableToggle = screen.getByLabelText(/habilitar plugin meshcentral/i);

    fireEvent.change(urlInput, { target: { value: 'https://mesh.empresa.local' } });
    fireEvent.change(userInput, { target: { value: 'meshadmin' } });
    fireEvent.change(pwdInput, { target: { value: 'Secret@123' } });
    fireEvent.click(enableToggle);

    fireEvent.click(screen.getByRole('button', { name: /testar conexão/i }));
    expect(
      await screen.findByText('Conexão com o servidor MeshCentral autenticada com sucesso!'),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /salvar configurações/i }));
    expect(
      await screen.findByText(/plugin meshcentral habilitado/i),
    ).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText('MeshCentral Ativo')).toBeInTheDocument();
    });
  });
});
