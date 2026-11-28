# Asset categorization workbook rollout

Source: **Asset Categorization.xlsx** (Sheet 1 + Sheet 2).

## Patch

`construction_management.patches.sync_mrg_asset_categorization_workbook`

- **Sheet 1 (13 items):** Sets `controlled_item_type=Asset`, `is_fixed_asset=1`, `is_stock_item=0`, and `asset_category` on catalog Items that were already Asset in Procurement.
- **Sheet 2 (7 items):** Retypes only when preflight passes (no submitted Assets when leaving Asset; no stock ledger when becoming Asset). Blocked rows are logged under `skipped` and are not updated.

## Local

```bash
cd /path/to/bench
bench --site <site> migrate
# Inspect log
bench --site <site> console
```

```python
import frappe
frappe.get_all("Error Log", filters={"method": "controlled_procurement"}, limit=5)
```

## Production (erp.mrggroup.ae)

1. Deploy `construction_management` containing this patch and catalog preflight changes.
2. `bench --site erp.mrggroup.ae migrate`
3. Confirm Asset Category names exist exactly:
   - `Tools & Equipments`
   - `Computer, Printers & Accessories- Office`
4. Spot-check Items in Desk and Controlled Procurement catalog.
5. Review patch log for Sheet 2 `skipped` rows; resolve assets/stock manually before retype if needed.

## Catalog UI

Item Edit requests now fail at **submit** (not CEO approve) when ERPNext would block the retype. Approval materialization clears `asset_category` when type is Consumable, Stockable, or Service.