import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { MemoryRouter } from 'react-router-dom'
import { DocumentsPage } from './DocumentsPage'

const api = vi.hoisted(() => ({
  getDocumentStatus: vi.fn(),
  listDocuments: vi.fn(),
}))

vi.mock('../api/client', () => api)

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

it('keeps focus in the search box after the search runs', async () => {
  api.listDocuments.mockResolvedValue({ items: [], total: 0, limit: 25, offset: 0 })
  render(
    <MemoryRouter initialEntries={['/documents']}>
      <DocumentsPage />
    </MemoryRouter>,
  )
  const input = screen.getByRole('searchbox')
  input.focus()
  fireEvent.change(input, { target: { value: 'acme' } })

  await waitFor(() =>
    expect(api.listDocuments).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: 'acme' }),
    ),
  )
  expect(screen.getByRole('searchbox')).toHaveFocus()
  expect(screen.getByRole('searchbox')).toHaveValue('acme')
})
