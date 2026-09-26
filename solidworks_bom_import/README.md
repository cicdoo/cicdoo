# SolidWorks BOM Import

Imports part dimensions, material and BOM structure exported from
SolidWorks into existing Odoo products, and builds the corresponding
Manufacturing BOM (`mrp.bom`).

## Why file-based

SolidWorks itself is a desktop CAD application with no reachable server API.
Only **SOLIDWORKS PDM Professional** exposes a web API, and integrating with
a specific customer's PDM server requires its URL and credentials. This
module instead reads a BOM table exported to CSV/XLSX, which needs no
network access, no macro/VBA code on the SolidWorks side, and works with
plain SolidWorks.

## Exporting from SolidWorks

1. Open the top-level assembly.
2. `Insert > Tables > Bill of Materials`.
3. Add custom-property columns for the values you want to bring into Odoo
   (Length, Width, Height, Weight, Material are typically already defined as
   custom properties on each part).
4. Right-click the table and export it, or copy it into Excel and save as
   `.xlsx` or `.csv`.

## Expected columns

Column headers are matched case-insensitively; only **Part Number** is
required.

| Column               | Required | Meaning                                             |
|----------------------|----------|------------------------------------------------------|
| Part Number          | yes      | Matches `product.template.sw_part_number`, falling back to the Internal Reference (`default_code`) |
| Parent Part Number   | no       | If set, a `mrp.bom` line is created/updated under this parent's BOM |
| Quantity             | no       | BOM line quantity (default 1)                        |
| UoM                   | no       | Unit of measure name for the BOM line                |
| Length / Width / Height | no    | Millimeters, stored on the product template          |
| Weight               | no       | Kilograms, stored on the product's standard `weight` field |
| Material             | no       | Free text, stored on the product template            |

## Import workflow

1. Manufacturing > SolidWorks Import > New.
2. Attach the exported `.csv` or `.xlsx` file.
3. Click **Import**.
4. Each row becomes a line with a state: `matched`, `unmatched`, `applied`
   or `error`. Only rows that match an **existing** product are updated —
   this module never creates new products. Re-running Import on the same
   batch is idempotent: dimensions are overwritten and BOM line quantities
   are updated in place rather than duplicated.
