import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import RemoteManagement from './components/RemoteManagement';

const originalFetch = window.fetch;

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderRemoteManagement(entry = '/remote/42?tab=software') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/remote/:deviceId" element={<RemoteManagement />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('RemoteManagement software tab', () => {
  beforeEach(() => {
    localStorage.setItem('token', 'fake-token');
  });

  afterEach(() => {
    window.fetch = originalFetch;
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('loads the installed software and filters by name', async () => {
    window.fetch = vi.fn(async (url) => {
      if (String(url).endsWith('/meshcentral/devices/42')) {
        return jsonResponse({
          id: 42,
          name: 'PC-42',
          online: true,
          tipo: 'PDV',
          allowed_permissions: ['MESHCENTRAL_SOFTWARE'],
        });
      }
      if (String(url).endsWith('/meshcentral/devices/42/software')) {
        return jsonResponse({
          ok: true,
          items: [
            { name: 'Editor Alpha', version: '1.0' },
            { name: 'Ferramenta Beta', version: '2.0' },
          ],
        });
      }
      return jsonResponse({});
    });

    renderRemoteManagement();

    expect(await screen.findByText('Editor Alpha')).toBeInTheDocument();
    expect(screen.getByText('Ferramenta Beta')).toBeInTheDocument();

    fireEvent.change(screen.getByRole('textbox', { name: 'Filtrar programas instalados' }), {
      target: { value: 'Beta' },
    });

    expect(screen.queryByText('Editor Alpha')).not.toBeInTheDocument();
    expect(screen.getByText('Ferramenta Beta')).toBeInTheDocument();
  });

  it('shows software request errors instead of an empty-results message', async () => {
    window.fetch = vi.fn(async (url) => {
      if (String(url).endsWith('/meshcentral/devices/42')) {
        return jsonResponse({
          id: 42,
          name: 'PC-42',
          online: true,
          tipo: 'PDV',
          allowed_permissions: ['MESHCENTRAL_SOFTWARE'],
        });
      }
      if (String(url).endsWith('/meshcentral/devices/42/software')) {
        return jsonResponse({ detail: 'O MeshCentral não retornou resposta do computador.' }, 502);
      }
      return jsonResponse({});
    });

    renderRemoteManagement();

    expect(await screen.findByText('O MeshCentral não retornou resposta do computador.')).toBeInTheDocument();
    expect(screen.queryByText('Nenhum software encontrado.')).not.toBeInTheDocument();
  });

  it('opens the remote session through the frontend origin without putting the Operion token in the URL', async () => {
    window.fetch = vi.fn(async (url) => {
      if (String(url).endsWith('/meshcentral/devices/42')) {
        return jsonResponse({
          id: 42,
          name: 'PC-42',
          online: true,
          tipo: 'PDV',
          allowed_permissions: ['MESHCENTRAL_DESKTOP'],
        });
      }
      if (String(url).includes('/meshcentral/devices/42/session?mode=desktop')) {
        return jsonResponse({
          proxy_path: '/api/meshcentral/proxy/?gotonode=node%2F%2Fpc42&viewmode=11',
        });
      }
      return jsonResponse({});
    });

    renderRemoteManagement('/remote/42?tab=desktop');

    const remoteFrame = await screen.findByTitle('MeshCentral desktop');
    expect(remoteFrame).toHaveAttribute(
      'src',
      `${window.location.origin}/api/meshcentral/proxy/?gotonode=node%2F%2Fpc42&viewmode=11`,
    );
    expect(remoteFrame.getAttribute('src')).not.toContain('op_token');
    expect(remoteFrame).toHaveAttribute('allowfullscreen');
    expect(remoteFrame.getAttribute('allow')).toContain('fullscreen');
  });
});
