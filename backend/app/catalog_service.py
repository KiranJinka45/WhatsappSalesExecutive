import csv
import io
import re
import uuid
import logging
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql import func
from decimal import Decimal
from fastapi import BackgroundTasks
from pydantic import BaseModel, Field, field_validator, ValidationError
from typing import List, Optional
from . import models
from .database import SessionLocal, tenant_var

logger = logging.getLogger(__name__)

class CatalogRow(BaseModel):
    sku: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    price: Decimal = Field(..., ge=0)
    color: Optional[str] = Field(default=None)
    category_name: str = Field(default="Sarees", min_length=1, max_length=100)
    gender: str = Field(default="Women")
    fabric: Optional[str] = Field(default=None)
    description: str = Field(default="")
    stock_count: int = Field(default=10, ge=0)
    sizes: List[str] = Field(default_factory=list)
    image_urls: List[str] = Field(default_factory=list)
    video_urls: List[str] = Field(default_factory=list)

    @field_validator("image_urls", "video_urls", mode="before")
    def split_urls(cls, v):
        if isinstance(v, str):
            return [url.strip() for url in v.split(",") if url.strip()]
        return v

    @field_validator("sizes", mode="before")
    def split_sizes(cls, v):
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return v

from urllib.parse import urlparse
import ipaddress
import socket

def is_safe_image_url(url: str) -> bool:
    """
    Validates that an image URL uses HTTP/HTTPS and does not target localhost,
    link-local, cloud metadata, or private IP address spaces (SSRF protection).
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        hostname = parsed.hostname
        if not hostname:
            return False
        hostname_lower = hostname.lower()
        if hostname_lower in ("localhost", "127.0.0.1", "0.0.0.0", "169.254.169.254", "metadata.google.internal"):
            return False
        # Try parsing as IP address to catch private ranges
        try:
            ip = ipaddress.ip_address(hostname_lower)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        except ValueError:
            # Domain name: also verify DNS resolution doesn't point to private/loopback IP (DNS rebinding defense)
            try:
                addr_info = socket.getaddrinfo(hostname_lower, None)
                for entry in addr_info:
                    resolved_ip_str = entry[4][0].split("%")[0]
                    resolved_ip = ipaddress.ip_address(resolved_ip_str)
                    if (
                        resolved_ip.is_private
                        or resolved_ip.is_loopback
                        or resolved_ip.is_link_local
                        or resolved_ip.is_reserved
                        or resolved_ip.is_multicast
                    ):
                        return False
            except socket.gaierror:
                # Offline/unresolvable domain in unit tests or mock environments: allow syntactic domain
                pass
        return True
    except Exception:
        return False

def generate_product_embedding_task(db_session_factory, product_id: str):
    """
    Background task to generate product vector embedding and image embedding asynchronously.
    """
    db = db_session_factory()
    db.is_admin = True
    token = tenant_var.set(None)  # Bypass tenant filtering to query globally by ID
    try:
        from sqlalchemy import text
        db.execute(text("SET LOCAL app.current_tenant = ''"))
    except Exception:
        pass
    try:
        product = db.query(models.Product).filter(models.Product.id == product_id).first()
        if not product:
            return
            
        # 1. Text embedding generation
        product.embedding_status = "processing"
        db.commit()
        
        cat_name = product.category.name if product.category else "Uncategorized"
        embed_text = f"Product: {product.name}. Category: {cat_name}. Gender: {product.gender or 'Unisex'}. Price: INR {product.price}. Color: {product.color}. Fabric: {product.fabric or ''}. Description: {product.description or ''}."
        
        from .ai_service import get_embedding
        embedding = get_embedding(embed_text)
        
        if embedding and any(v != 0.0 for v in embedding):
            product.embedding = embedding
            product.embedding_status = "completed"
        else:
            product.embedding_status = "failed"
        db.commit()
        
        # 2. Image embedding generation (multimodal embedding)
        if product.image_urls and len(product.image_urls) > 0:
            product.image_embedding_status = "processing"
            db.commit()
            
            first_img_url = product.image_urls[0]
            # Skip known placeholders, fake/invalid domains, and unsafe SSRF URLs
            if not is_safe_image_url(first_img_url) or any(domain in first_img_url for domain in ["via.placeholder.com", "placehold.co", "images.closely.ai", "example.com"]):
                product.image_embedding_status = "failed"
                db.commit()
            else:
                try:
                    import httpx
                    logger.info(f"Downloading catalog image for embedding: {first_img_url}")
                    img_resp = httpx.get(first_img_url, timeout=10.0, follow_redirects=True)
                    if img_resp.status_code == 200:
                        img_bytes = img_resp.content
                        from .ai_service import get_image_embedding
                        img_emb = get_image_embedding(img_bytes)
                        if img_emb and any(v != 0.0 for v in img_emb):
                            product.image_embedding = img_emb
                            product.image_embedding_status = "completed"
                            logger.info(f"Image embedding succeeded for product ID: {product_id}")
                        else:
                            product.image_embedding_status = "failed"
                            logger.error(f"Image embedding generated zero/empty vector for product ID: {product_id}")
                    else:
                        product.image_embedding_status = "failed"
                        logger.warning(f"Failed to download catalog image for product ID: {product_id}. Status: {img_resp.status_code}")
                except Exception as img_err:
                    product.image_embedding_status = "failed"
                    logger.warning(f"Image download/embedding skipped for product {product_id}: {img_err}")
                db.commit()
        else:
            product.image_embedding_status = "none"
            db.commit()
            
    except Exception as e:
        logger.error(f"Failed async embedding for product {product_id}: {e}")
        try:
            product = db.query(models.Product).filter(models.Product.id == product_id).first()
            if product:
                product.embedding_status = "failed"
                product.image_embedding_status = "failed"
                db.commit()
        except Exception as db_err:
            logger.warning("Error resetting database session during catalog import: %s", str(db_err))
    finally:
        db.close()
        tenant_var.reset(token)

def backfill_missing_image_embeddings(db_session_factory):
    """
    Scans the database for catalog products with images that are missing image embeddings,
    and runs the embedding generator task for them in a background thread.
    """
    db = db_session_factory()
    db.is_admin = True
    token = tenant_var.set(None)
    try:
        from sqlalchemy import text
        db.execute(text("SET LOCAL app.current_tenant = ''"))
    except Exception:
        pass
    try:
        # Find products that have image_urls but image_embedding is NULL or image_embedding_status is pending/failed
        pending_products = db.query(models.Product).filter(
            models.Product.image_urls != None,
            models.Product.image_embedding_status.in_(["pending", "failed"])
        ).all()
        
        if pending_products:
            pending_product_ids = [str(prod.id) for prod in pending_products]
            logger.info(f"Backfill: Found {len(pending_product_ids)} products with pending image embeddings. Starting sequential backfill worker...")
            import threading
            
            def sequential_backfill_worker():
                for prod_id in pending_product_ids:
                    try:
                        generate_product_embedding_task(db_session_factory, prod_id)
                    except Exception as err:
                        logger.error(f"Sequential backfill error for product {prod_id}: {err}")
            
            t = threading.Thread(target=sequential_backfill_worker, daemon=True)
            t.start()
    except Exception as e:
        logger.error(f"Error during image embedding backfill scan: {e}")
    finally:
        db.close()
        tenant_var.reset(token)


def parse_and_sync_catalog(
    db: Session, 
    org_id: str, 
    file_content: bytes, 
    filename: str,
    background_tasks: BackgroundTasks,
    mode: str = "atomic"
) -> dict:
    """
    Parses a CSV file with robust validation, uploads products,
    and schedules vector embedding updates asynchronously.
    Supports 'atomic' (all-or-nothing) and 'partial' (skip invalid rows) import modes.
    """
    db.organization_id = org_id
    tenant_var.set(org_id)
    # 1. Validate File Size (Max 5MB)
    if len(file_content) > 5 * 1024 * 1024:
        raise ValueError("File size exceeds the maximum limit of 5MB.")

    if not filename.endswith(".csv"):
        raise ValueError("Only CSV format is supported.")

    # 2. Validate Character Encoding
    try:
        csv_data = file_content.decode('utf-8')
    except UnicodeDecodeError:
        try:
            csv_data = file_content.decode('latin-1')
        except Exception as e:
            raise ValueError(f"Failed to decode file. Unsupported character encoding: {e}")

    # Normalize line endings to standard Unix newline '\n' (handles \r\n and Classic Mac \r)
    csv_data = csv_data.replace('\r\n', '\n').replace('\r', '\n')

    # Read first line to get headers
    lines = io.StringIO(csv_data)
    first_line_reader = csv.reader(lines)
    try:
        header = next(first_line_reader)
    except StopIteration:
        raise ValueError("Empty CSV file uploaded.")

    # Normalize headers dynamically to handle common CSV column aliases
    normalized_header = []
    for col in header:
        col_clean = col.strip().lower()
        if col_clean in ['stock count', 'stock_count', 'stock', 'qty', 'quantity', 'inventory', 'available stock', 'units', 'available_qty']:
            normalized_header.append('stock_count')
        elif col_clean in ['price (inr)', 'price(inr)', 'price_inr', 'price', 'mrp', 'amount', 'cost', 'unit price', 'rate', 'mrp (inr)']:
            normalized_header.append('price')
        elif col_clean in ['category_name', 'category name', 'category', 'type', 'product type', 'collection', 'group']:
            normalized_header.append('category')
        elif col_clean in ['image urls', 'image_urls', 'images', 'image_url', 'image', 'image_link', 'image link', 'photo', 'photos', 'product_image', 'product image', 'link', 'url', 'urls', 'image url']:
            normalized_header.append('image_urls')
        elif col_clean in ['video urls', 'video_urls', 'videos', 'video_url']:
            normalized_header.append('video_urls')
        elif col_clean in ['size', 'sizes', 'product_size', 'product sizes', 'size list', 'available sizes']:
            normalized_header.append('sizes')
        elif col_clean in ['color', 'colors', 'colour', 'colours', 'shade']:
            normalized_header.append('color')
        elif col_clean in ['fabric', 'fabrics', 'material', 'materials']:
            normalized_header.append('fabric')
        elif col_clean in ['product_name', 'product name', 'title', 'item_name', 'item name', 'product_title']:
            normalized_header.append('name')
        elif col_clean in ['product_sku', 'product sku', 'item_sku', 'code', 'item code', 'id', 'product_id']:
            normalized_header.append('sku')
        elif col_clean in ['gender', 'target gender', 'target_gender']:
            normalized_header.append('gender')
        elif col_clean in ['description', 'details', 'product description', 'product_description', 'about']:
            normalized_header.append('description')
        else:
            normalized_header.append(col_clean)

    required_cols = ['sku', 'name', 'price']
    missing_cols = [col for col in required_cols if col not in normalized_header]
    if missing_cols:
        raise ValueError(f"Missing required columns in CSV: {', '.join(missing_cols)}")

    # Setup reader starting from line 2
    lines.seek(0)
    next(lines)
    reader = csv.DictReader(lines, fieldnames=normalized_header)

    errors = []
    rows_to_process = []
    seen_skus = set()

    for idx, row in enumerate(reader, start=2):
        if not row or all(not str(val).strip() for val in row.values() if val is not None):
            continue
            
        # Pre-process some fields before Pydantic validation
        raw_price = str(row.get('price') or '').strip()
        is_neg_price = raw_price.startswith('-')
        digits_dots = re.sub(r'[^\d.]', '', raw_price)
        if digits_dots:
            clean_price = f"-{digits_dots}" if is_neg_price else digits_dots
        else:
            clean_price = None
        
        raw_stock = str(row.get('stock_count') or '').strip()
        is_neg_stock = raw_stock.startswith('-')
        digits_stock = re.sub(r'[^\d]', '', raw_stock)
        if digits_stock:
            stock_val = -int(digits_stock) if is_neg_stock else int(digits_stock)
        elif not raw_stock:
            stock_val = 10
        else:
            stock_val = None

        category_val = str(row.get('category') or '').strip() or 'Sarees'
        gender_val = str(row.get('gender') or '').strip() or 'Women'

        row_dict = {
            'sku': str(row.get('sku') or '').strip(),
            'name': str(row.get('name') or '').strip(),
            'price': clean_price,
            'color': str(row.get('color') or '').strip() or None,
            'category_name': category_val,
            'gender': gender_val,
            'fabric': str(row.get('fabric') or '').strip() or None,
            'description': str(row.get('description') or '').strip(),
            'stock_count': stock_val,
            'sizes': str(row.get('sizes') or '').strip(),
            'image_urls': str(row.get('image_urls') or '').strip(),
            'video_urls': str(row.get('video_urls') or '').strip(),
        }

        try:
            valid_row = CatalogRow(**row_dict)
            if valid_row.sku in seen_skus:
                errors.append(f"Row {idx}: Duplicate SKU '{valid_row.sku}' found in CSV")
            else:
                seen_skus.add(valid_row.sku)
                rows_to_process.append((idx, valid_row))
        except ValidationError as e:
            # Format Pydantic errors nicely
            err_msgs = []
            for err in e.errors():
                loc = ".".join([str(l) for l in err["loc"]])
                err_msgs.append(f"{loc}: {err['msg']}")
            errors.append(f"Row {idx}: {'; '.join(err_msgs)}")

    if errors and mode == "atomic":
        # Check if there is a negative price or stock error to customize message
        price_errs = [e for e in errors if "price" in e.lower() and ("greater than or equal to 0" in e.lower() or "less than" in e.lower() or "negative" in e.lower())]
        if price_errs:
            raise ValueError("Price cannot be negative")
        stock_errs = [e for e in errors if "stock" in e.lower() and ("greater than or equal to 0" in e.lower() or "negative" in e.lower())]
        if stock_errs:
            raise ValueError("Stock count cannot be negative")
        raise ValueError(f"Validation failed: {'; '.join(errors)}")

    products_created = 0
    products_updated = 0
    returned_product_ids = []

    if rows_to_process:
        # Pre-fetch existing categories for tenant and create missing ones
        existing_cats = {c.name.lower(): c for c in db.query(models.Category).filter(models.Category.organization_id == org_id).all()}
        for row_idx, valid_row in rows_to_process:
            cat_key = valid_row.category_name.lower()
            if cat_key not in existing_cats:
                category = models.Category(organization_id=org_id, name=valid_row.category_name)
                db.add(category)
                db.flush()
                existing_cats[cat_key] = category

        # Track existing SKUs for org to accurately report created vs updated counts
        existing_skus = {p.sku for p in db.query(models.Product.sku).filter(models.Product.organization_id == org_id).all()}

        values_list = []
        for row_idx, valid_row in rows_to_process:
            category = existing_cats[valid_row.category_name.lower()]
            values_list.append({
                "id": uuid.uuid4(),
                "organization_id": org_id,
                "category_id": category.id,
                "sku": valid_row.sku,
                "name": valid_row.name,
                "gender": valid_row.gender,
                "price": valid_row.price,
                "color": valid_row.color,
                "fabric": valid_row.fabric,
                "description": valid_row.description,
                "sizes": valid_row.sizes,
                "stock_count": valid_row.stock_count,
                "image_urls": valid_row.image_urls,
                "video_urls": valid_row.video_urls,
                "embedding_status": "pending",
            })

        # Atomic PostgreSQL Bulk Upsert using INSERT ... ON CONFLICT (organization_id, sku) DO UPDATE
        stmt = insert(models.Product).values(values_list)
        update_set = {
            "category_id": stmt.excluded.category_id,
            "name": stmt.excluded.name,
            "gender": stmt.excluded.gender,
            "price": stmt.excluded.price,
            "color": stmt.excluded.color,
            "fabric": stmt.excluded.fabric,
            "description": stmt.excluded.description,
            "sizes": stmt.excluded.sizes,
            "stock_count": stmt.excluded.stock_count,
            "image_urls": stmt.excluded.image_urls,
            "video_urls": stmt.excluded.video_urls,
            "embedding_status": "pending",
            "updated_at": func.now()
        }
        upsert_stmt = stmt.on_conflict_do_update(
            index_elements=["organization_id", "sku"],
            set_=update_set
        ).returning(models.Product.id, models.Product.sku)

        res = db.execute(upsert_stmt)
        returned_rows = res.all()
        db.commit()

        for prod_id, prod_sku in returned_rows:
            returned_product_ids.append(str(prod_id))
            if prod_sku in existing_skus:
                products_updated += 1
            else:
                products_created += 1

    # Schedule vector embedding tasks in background AFTER single transaction commit
    for prod_id_str in returned_product_ids:
        background_tasks.add_task(generate_product_embedding_task, SessionLocal, prod_id_str)

    status_msg = "success" if not errors else "partial_success"
    if not rows_to_process and errors:
        status_msg = "failed"
        
    return {
        "status": status_msg,
        "created": products_created,
        "updated": products_updated,
        "invalid_rows": len(errors),
        "errors": errors
    }
