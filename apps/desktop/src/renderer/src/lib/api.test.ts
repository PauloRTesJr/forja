import { afterEach, expect, it, vi } from 'vitest'
import { checkCatalog, updateCatalog } from './api'

afterEach(() => vi.unstubAllGlobals())

it('checks once without applying a new catalog', async () => {
  const result = { source: 'GitHub', available: true }
  const send = vi.fn().mockResolvedValue(Response.json(result))
  vi.stubGlobal('fetch', send)
  expect(await checkCatalog()).toEqual(result)
  expect(send).toHaveBeenCalledTimes(1)
  expect(send).toHaveBeenCalledWith('forja://core/v1/models/catalog-update', expect.objectContaining({ method: 'GET' }))
})

it('asks the core to update the catalog and reports a deferred engine refresh', async () => {
  const result = { source: 'GitHub', changed: true, local_changed: true, pending: true }
  const send = vi.fn().mockResolvedValue(Response.json(result))
  vi.stubGlobal('fetch', send)
  expect(await updateCatalog()).toEqual(result)
  expect(send).toHaveBeenCalledWith('forja://core/v1/models/update-catalog', expect.objectContaining({ method: 'POST' }))
})

it('passes the reason for keeping the previous catalog to the screen', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ detail: 'Catalog unchanged. Bad rank.' }, { status: 422 })))
  await expect(updateCatalog()).rejects.toThrow('Catalog unchanged. Bad rank.')
})
