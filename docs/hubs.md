# Model hubs (fal.ai, OpenRouter)

A model hub runs hosted models for you, for a price. Connecting one gives Forja access to models too large for your GPU, such as Hunyuan3D 3.1 or TRELLIS.2, with one API key. Two hubs can be connected, side by side: **fal.ai**, with the larger catalog, and **OpenRouter**, whose [3D API](https://openrouter.ai/docs/guides/overview/multimodal/3d-generation) is an alpha. Local models stay the default: a hosted model runs only when you choose it.

## Connect

Create an API key in your [fal.ai](https://fal.ai/dashboard/keys) or [OpenRouter](https://openrouter.ai/settings/keys) account, then:

**In the app:** Settings, **Add a provider**, choose the hub and paste the key. The Models screen has the same buttons.

**From a terminal**, the key comes on stdin so it stays out of your shell history:

```sh
forja hubs connect fal < fal-key.txt
forja hubs connect openrouter < openrouter-key.txt
forja hubs ls
```

Forja tests the key and keeps it in the OS keychain. fal.ai starts with the [current recommendations](../core/internal/config/catalog.json), OpenRouter with every model of its list that Forja can use. The recommendations include Meshy 7.5, Seed3D 3.0, Tripo H3.5, Hunyuan 3D v3.6 and Hyper3D Low Poly.

Already connected? [Update the catalog](models.md#refresh-the-model-catalog), then open the fal.ai hub to add the models you want. Updating keeps your current selection, stage pins and custom prices. From the CLI, run `forja models update-catalog` and then `forja hubs search fal` to see the new recommendations first.

## Find and add other models

Any image-to-3D model in fal's catalog can join when its inputs and outputs map onto a stage:

- one image in, a GLB out: shape and texture in one step;
- an image and a mesh in: texture;
- a field per view (`front_image_url`, `back_image_url`, ...) or a list of images: a model that reads side views. One that requires a view runs only on jobs that have it.

```sh
forja hubs search fal trellis        # catalog models Forja can use
forja hubs add fal fal-ai/trellis-2  # checks the model's schema first
forja hubs rm fal fal-ai/trellis-2   # a stage pinned to it goes back to automatic
```

On OpenRouter the commands are the same (`forja hubs search openrouter`). A model can join when it takes an image and can return a GLB; it reads side views when its description lists `images`.

## Use a hosted model

Hosted models are paid, so a preset never picks one by itself. Pin a stage to one:

```sh
forja models pin shape fal-ai/trellis-2 --provider fal
forja models unpin shape
```

or, in Settings, turn on **Let paid providers step in** (`routing.allow_paid_fallback`) so a stage no free provider can run may use one.

The price shows before a job is queued: on Generate, and with `forja generate --estimate`, `forja generate --dry-run` or `forja presets show <preset>` ([estimates](routing.md#estimates-before-queueing)). An entry in the [price table](routing.md#the-price-table) named after a model's id replaces the price the hub reports. When a hosted model does both shape and texture, the job skips its own later shape and texture stages (and the optional stages that refine them); bake transfers the hosted model's colors onto the low-poly mesh. Inputs go to the hub inline; results come back into your library.

## Spending limits

Limits are in US dollars, for every paid provider; 0 means no limit. A job is checked when it is submitted, against its paid stages' prices, what queued jobs are expected to spend and the costs already recorded, and again before its paid stages start ([spending limits](routing.md#spending-limits)).

| Limit | Setting | A job is refused when |
|---|---|---|
| Per image | `routing.budget_usd.per_job` | its paid stages cost more |
| Per day | `routing.budget_usd.per_day` | it would take today's spending past the limit |
| Per month | `routing.budget_usd.per_month` | it would take this month's spending past the limit |

While any limit is set, a hosted model with no known price is refused, because its cost cannot be checked in advance. A model fal prices in its own compute units has none until you give it a price per image: Settings, **Prices**, or `forja prices set <model-id> <usd>`.

fal charges a generation once its model starts on it, whatever happens next, so Forja records the price from then: for a generation that fails, is cancelled, or whose result cannot be fetched. When Forja loses track of a generation (fal stops answering, or it takes over 30 minutes), it cancels it, which fal does only while it is still queued.

```sh
forja config set routing.budget_usd.per_day=5
forja spend          # today, this month, and the limits
```

Rented GPUs ([cloud](cloud.md)) count toward the same spending limits, and the [routing policies](routing.md#routing-policies) decide when a paid provider is used at all.

### What OpenRouter charges

OpenRouter says what each finished generation cost, and Forja records that amount. Before the job, the estimate is the model's entry in the price table, else the base price OpenRouter lists, which leaves out surcharges for roughness and metallic maps or side views.

A generation OpenRouter reports as failed is not charged. One it accepted cannot be stopped: cancelling the job in Forja does not cancel it there, so Forja records its expected price. The same holds when Forja loses track of it.

## OpenRouter's limits

- The API is an alpha: OpenRouter may change it without notice, and a Forja update may then be needed.
- It runs in OpenRouter's Global data region only: a key kept to another region is refused.
- Zero data retention is not available for 3D. Your reference image goes to OpenRouter and to the company that runs the model.
- A generation usually takes 4 to 8 minutes.
