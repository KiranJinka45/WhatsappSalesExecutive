import logging
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query, status, BackgroundTasks
from sqlalchemy.orm import Session
from typing import List, Optional
from decimal import Decimal
from ..database import get_db, SessionLocal
from .. import models, schemas, security, catalog_service

logger = logging.getLogger(__name__)
from ..catalog_service import generate_product_embedding_task

router = APIRouter(prefix="/api/catalog", tags=["catalog"], responses={401: {"description": "Unauthorized"}, 400: {"description": "Bad Request"}})

@router.post("/import/csv", status_code=status.HTTP_200_OK)
@router.post("/upload", status_code=status.HTTP_200_OK)
async def upload_catalog(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Query("atomic", description="Import mode: 'atomic' or 'partial'"),
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    if not file.filename.endswith(('.csv', '.xlsx', '.xls')):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid file format. Upload CSV or Excel file."
        )
    try:
        contents = await file.read()
        result = catalog_service.parse_and_sync_catalog(
            db, str(org.id), contents, file.filename, background_tasks, mode=mode
        )
        return result
    except ValueError as ve:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(ve)
        )
    except Exception as e:
        logger.error(f"Catalog upload error: {e}", exc_info=True)
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Upload failed: {str(e)}"
        )

import uuid
import os
from fastapi import Request

@router.post("/upload-image", status_code=status.HTTP_201_CREATED)
async def upload_catalog_image(
    request: Request,
    file: UploadFile = File(...),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    allowed_mimes = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"}
    if not file.content_type or file.content_type.lower() not in allowed_mimes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File must be a raster image (JPEG, PNG, WebP, or GIF)."
        )

    max_upload_bytes = 10 * 1024 * 1024
    contents = await file.read()
    if not contents or len(contents) > max_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Image must be non-empty and under 10 MB."
        )

    if contents.startswith(b"\xff\xd8\xff"):
        ext = ".jpg"
    elif contents.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = ".png"
    elif contents[:4] == b"RIFF" and contents[8:12] == b"WEBP":
        ext = ".webp"
    elif contents[:6] in (b"GIF87a", b"GIF89a"):
        ext = ".gif"
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or unsupported image file signature. Only JPEG, PNG, WebP, and GIF are allowed."
        )

    unique_filename = f"{org.id}_{uuid.uuid4().hex[:10]}{ext}"
    upload_dir = "static/uploads"
    os.makedirs(upload_dir, exist_ok=True)
    file_path = os.path.join(upload_dir, unique_filename)

    with open(file_path, "wb") as f:
        f.write(contents)

    base_url = str(request.base_url).rstrip("/")
    if "onrender.com" in base_url and base_url.startswith("http://"):
        base_url = base_url.replace("http://", "https://")

    image_url = f"{base_url}/static/uploads/{unique_filename}"
    return {"url": image_url, "filename": unique_filename}

from sqlalchemy import or_

@router.get("/products", response_model=List[schemas.ProductOut])
def get_products(
    q: Optional[str] = Query(None, description="Semantic search query"),
    category_id: Optional[str] = Query(None),
    gender: Optional[str] = Query(None),
    min_price: Optional[Decimal] = Query(None),
    max_price: Optional[Decimal] = Query(None),
    color: Optional[str] = Query(None),
    fabric: Optional[str] = Query(None),
    in_stock: Optional[bool] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org)
):
    extracted_entities = {}
    if q and q.strip():
        try:
            from ..ai.entity_extractor import extract_entities
            extracted_entities = extract_entities(q)
        except Exception as err:
            logger.warning(f"Entity extraction failed for query '{q}': {err}")

    # Merge extracted entities if explicit parameters were not supplied
    if min_price is None and extracted_entities.get("budget_min") is not None:
        try:
            min_price = Decimal(str(extracted_entities["budget_min"]))
        except Exception:
            pass
    if max_price is None and extracted_entities.get("budget_max") is not None:
        try:
            max_price = Decimal(str(extracted_entities["budget_max"]))
        except Exception:
            pass
    if color is None and extracted_entities.get("color"):
        color = str(extracted_entities["color"])
    if fabric is None and extracted_entities.get("fabric"):
        fabric = str(extracted_entities["fabric"])
    if gender is None and extracted_entities.get("gender"):
        gender = str(extracted_entities["gender"])

    query = db.query(models.Product)

    # 1. Apply all structured filters first
    if category_id:
        query = query.filter(models.Product.category_id == category_id)
    elif extracted_entities.get("product_type"):
        cat_name = str(extracted_entities["product_type"])
        query = query.join(models.Category, isouter=True).filter(
            or_(models.Category.name.ilike(f"%{cat_name}%"), models.Product.name.ilike(f"%{cat_name}%"))
        )

    if gender:
        query = query.filter(or_(models.Product.gender.ilike(f"%{gender}%"), models.Product.gender.is_(None)))
    if min_price is not None:
        query = query.filter(models.Product.price >= min_price)
    if max_price is not None:
        query = query.filter(models.Product.price <= max_price)
    if color:
        query = query.filter(models.Product.color.ilike(f"%{color}%"))
    if fabric:
        query = query.filter(models.Product.fabric.ilike(f"%{fabric}%"))
    if in_stock is True:
        query = query.filter(models.Product.stock_count > 0)
    elif in_stock is False:
        query = query.filter(models.Product.stock_count == 0)

    # 2. Search execution: If structured entities were extracted, return entity-filtered results deterministically
    has_structured_filters = bool(
        category_id or gender or min_price is not None or max_price is not None or color or fabric or extracted_entities.get("product_type")
    )

    if has_structured_filters:
        entity_results = query.order_by(models.Product.created_at.desc()).offset(offset).limit(limit).all()
        if entity_results:
            return entity_results

    # 3. Fallback text or vector similarity search if query provided and no structured results found
    if q and q.strip():
        search_str = q.strip()
        pattern = f"%{search_str}%"

        # Check for direct text matches across fields
        text_match_query = query.filter(
            or_(
                models.Product.sku.ilike(pattern),
                models.Product.name.ilike(pattern),
                models.Product.color.ilike(pattern),
                models.Product.fabric.ilike(pattern),
                models.Product.description.ilike(pattern)
            )
        )
        text_results = text_match_query.offset(offset).limit(limit).all()
        if text_results:
            return text_results

        # Fallback to vector semantic search
        try:
            from ..ai_service import get_embedding
            query_embedding = get_embedding(search_str)
            if query_embedding and any(v != 0 for v in query_embedding):
                query = query.filter(models.Product.embedding_status == "completed").order_by(
                    models.Product.embedding.cosine_distance(query_embedding)
                )
            else:
                query = query.order_by(models.Product.created_at.desc())
        except Exception as err:
            logger.warning(f"Vector search failed: {err}")
            query = query.order_by(models.Product.created_at.desc())
    else:
        query = query.order_by(models.Product.created_at.desc())

    return query.offset(offset).limit(limit).all()

@router.post("/products", response_model=schemas.ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(
    product_in: schemas.ProductCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    # Check duplicate SKU
    existing = db.query(models.Product).filter(
        models.Product.organization_id == org.id,
        models.Product.sku == product_in.sku
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Product SKU {product_in.sku} already exists."
        )

    # Category resolver
    cat_id = None
    if product_in.category_name:
        category = db.query(models.Category).filter(
            models.Category.organization_id == org.id,
            models.Category.name.ilike(product_in.category_name)
        ).first()
        if not category:
            category = models.Category(organization_id=org.id, name=product_in.category_name)
            db.add(category)
            db.commit()
            db.refresh(category)
        cat_id = category.id

    new_prod = models.Product(
        organization_id=org.id,
        category_id=cat_id,
        sku=product_in.sku,
        name=product_in.name,
        gender=product_in.gender,
        price=product_in.price,
        color=product_in.color,
        fabric=product_in.fabric,
        description=product_in.description,
        sizes=product_in.sizes,
        stock_count=product_in.stock_count,
        image_urls=product_in.image_urls,
        video_urls=product_in.video_urls,
        embedding_status="pending"
    )
    db.add(new_prod)
    db.commit()
    db.refresh(new_prod)

    # Schedule the embedding generation asynchronously
    background_tasks.add_task(generate_product_embedding_task, SessionLocal, str(new_prod.id))
    return new_prod

@router.put("/products/{id}", response_model=schemas.ProductOut, responses={404: {"description": "Product not found"}})
def update_product(
    id: str,
    product_in: schemas.ProductUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    product = db.query(models.Product).filter(
        models.Product.organization_id == org.id,
        models.Product.id == id
    ).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    update_data = product_in.model_dump(exclude_unset=True)

    # Handle Category Update
    if "category_name" in update_data:
        category_name = update_data.pop("category_name")
        if category_name:
            category = db.query(models.Category).filter(
                models.Category.organization_id == org.id,
                models.Category.name.ilike(category_name)
            ).first()
            if not category:
                category = models.Category(organization_id=org.id, name=category_name)
                db.add(category)
                db.commit()
                db.refresh(category)
            product.category_id = category.id
        else:
            product.category_id = None

    # Apply updates
    for field, value in update_data.items():
        setattr(product, field, value)

    # Mark status as pending for recalculation
    product.embedding_status = "pending"
    db.commit()
    db.refresh(product)

    # Schedule the embedding generation asynchronously
    background_tasks.add_task(generate_product_embedding_task, SessionLocal, str(product.id))
    return product

@router.delete("/products/{id}", status_code=status.HTTP_204_NO_CONTENT, responses={404: {"description": "Product not found"}})
def delete_product(
    id: str,
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    product = db.query(models.Product).filter(
        models.Product.organization_id == org.id,
        models.Product.id == id
    ).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    
    db.delete(product)
    db.commit()
    return None

@router.get("/public/products", responses={404: {"description": "Store not found"}})
def get_public_products(
    tenant_slug: str = Query(..., description="Slugified name of the store"),
    category: Optional[str] = Query(None),
    sku: Optional[str] = Query(None),
    min_price: Optional[Decimal] = Query(None),
    max_price: Optional[Decimal] = Query(None),
    db: Session = Depends(get_db)
):
    import re
    from sqlalchemy import text
    from ..database import tenant_var

    def get_slug(name: str) -> str:
        return re.sub(r'[^a-z0-9]+', '-', (name or "").lower()).strip('-')

    clean_slug = get_slug(tenant_slug)
    if not clean_slug:
        raise HTTPException(status_code=404, detail="Store not found")

    old_is_admin = getattr(db, "is_admin", False)
    token = tenant_var.set(None)
    db.organization_id = None
    db.is_admin = True
    try:
        orgs = db.query(models.Organization).filter(
            models.Organization.deleted_at.is_(None)
        ).all()
        target_org = None
        for o in orgs:
            if get_slug(o.name) == clean_slug:
                target_org = o
                break
        if not target_org:
            raise HTTPException(status_code=404, detail="Store not found")

        db.is_admin = False
        tenant_var.set(target_org.id)
        db.organization_id = target_org.id
        try:
            db.execute(text("SET LOCAL app.current_tenant = :org_id"), {"org_id": str(target_org.id)})
        except Exception:
            pass

        query = db.query(models.Product).filter(
            models.Product.organization_id == target_org.id,
            models.Product.stock_count > 0
        )

        if sku and sku.strip():
            query = query.filter(models.Product.sku.ilike(sku.strip()))

        if category and category.strip():
            cat_pat = f"%{category.strip()}%"
            query = query.filter(
                or_(
                    models.Product.name.ilike(cat_pat),
                    models.Product.fabric.ilike(cat_pat),
                    models.Product.color.ilike(cat_pat)
                )
            )

        if min_price is not None:
            query = query.filter(models.Product.price >= min_price)
        if max_price is not None:
            query = query.filter(models.Product.price <= max_price)

        products = query.order_by(models.Product.price.asc()).limit(50).all()

        res_list = []
        for p in products:
            res_list.append({
                "id": str(p.id),
                "sku": p.sku,
                "name": p.name,
                "price": float(p.price),
                "image_url": p.image_urls[0] if p.image_urls and len(p.image_urls) > 0 else "https://via.placeholder.com/300"
            })
        return res_list
    finally:
        db.is_admin = old_is_admin
        db.organization_id = None
        tenant_var.reset(token)


STARTER_PACKS = {
    "silk_sarees": [
        {
            "sku": "SAREE-KAN-001",
            "name": "Kanchipuram Pure Silk Saree (Crimson Red & Gold Zari)",
            "category_name": "Silk Sarees",
            "gender": "women",
            "price": 6499.00,
            "color": "Red",
            "fabric": "Pure Silk",
            "description": "Authentic handwoven Kanchipuram pure silk saree with heavy gold zari border and rich pallu. Comes with unstitched blouse piece.",
            "sizes": ["Free Size"],
            "stock_count": 12,
            "image_urls": ["https://images.unsplash.com/photo-1610030469983-98e550d6193c?w=600&auto=format&fit=crop&q=80"]
        },
        {
            "sku": "SAREE-BAN-002",
            "name": "Banarasi Handwoven Katan Silk Saree (Royal Blue)",
            "category_name": "Silk Sarees",
            "gender": "women",
            "price": 4899.00,
            "color": "Blue",
            "fabric": "Katan Silk",
            "description": "Traditional Banarasi woven silk saree featuring intricate floral kadwa motifs and lustrous finish.",
            "sizes": ["Free Size"],
            "stock_count": 15,
            "image_urls": ["https://images.unsplash.com/photo-1583391733956-3750e0ff4e8b?w=600&auto=format&fit=crop&q=80"]
        },
        {
            "sku": "SAREE-SOF-003",
            "name": "Soft Silk Pastel Festive Saree (Mint Green & Rose Gold)",
            "category_name": "Silk Sarees",
            "gender": "women",
            "price": 2999.00,
            "color": "Green",
            "fabric": "Soft Silk",
            "description": "Lightweight and breathable soft silk saree in pleasant pastel mint green with subtle rose gold zari work.",
            "sizes": ["Free Size"],
            "stock_count": 20,
            "image_urls": ["https://images.unsplash.com/photo-1617627143750-d86bc21e42bb?w=600&auto=format&fit=crop&q=80"]
        },
        {
            "sku": "SAREE-DHR-004",
            "name": "Dharmavaram Traditional Bridal Silk Saree (Deep Maroon)",
            "category_name": "Silk Sarees",
            "gender": "women",
            "price": 7999.00,
            "color": "Maroon",
            "fabric": "Pure Silk",
            "description": "Exquisite bridal silk saree with broad temple border and contrasting golden zari weaving.",
            "sizes": ["Free Size"],
            "stock_count": 8,
            "image_urls": ["https://images.unsplash.com/photo-1610030469983-98e550d6193c?w=600&auto=format&fit=crop&q=80"]
        },
        {
            "sku": "SAREE-MYS-005",
            "name": "Mysore Crepe Silk Lightweight Saree (Mustard Yellow)",
            "category_name": "Silk Sarees",
            "gender": "women",
            "price": 3299.00,
            "color": "Yellow",
            "fabric": "Crepe Silk",
            "description": "Elegant crepe silk saree known for smooth drape, subtle sheen, and effortless maintenance.",
            "sizes": ["Free Size"],
            "stock_count": 18,
            "image_urls": ["https://images.unsplash.com/photo-1583391733956-3750e0ff4e8b?w=600&auto=format&fit=crop&q=80"]
        }
    ],
    "ethnic_wear": [
        {
            "sku": "KURTI-ANK-001",
            "name": "Anarkali Floor-Length Kurti Set with Dupatta (Teal Blue)",
            "category_name": "Kurtis & Sets",
            "gender": "women",
            "price": 2499.00,
            "color": "Teal",
            "fabric": "Georgette",
            "description": "Flared Anarkali kurti set paired with matching pants and floral printed organza dupatta.",
            "sizes": ["S", "M", "L", "XL", "XXL"],
            "stock_count": 25,
            "image_urls": ["https://images.unsplash.com/photo-1583391733956-3750e0ff4e8b?w=600&auto=format&fit=crop&q=80"]
        },
        {
            "sku": "KURTI-CHK-002",
            "name": "Lucknowi Chikankari Hand-Embroidered Cotton Kurti (White)",
            "category_name": "Kurtis & Sets",
            "gender": "women",
            "price": 1599.00,
            "color": "White",
            "fabric": "Cotton",
            "description": "Authentic hand-embroidered Lucknowi chikankari straight kurti with delicate shadow and murri stitch work.",
            "sizes": ["M", "L", "XL"],
            "stock_count": 30,
            "image_urls": ["https://images.unsplash.com/photo-1617627143750-d86bc21e42bb?w=600&auto=format&fit=crop&q=80"]
        },
        {
            "sku": "KURTI-VLV-003",
            "name": "Festive Velvet Straight Kurti with Zari Border (Emerald Green)",
            "category_name": "Kurtis & Sets",
            "gender": "women",
            "price": 3499.00,
            "color": "Green",
            "fabric": "Velvet",
            "description": "Plush micro-velvet festive kurti with intricate gold zari sleeve detailing and sweetheart neckline.",
            "sizes": ["S", "M", "L", "XL"],
            "stock_count": 10,
            "image_urls": ["https://images.unsplash.com/photo-1610030469983-98e550d6193c?w=600&auto=format&fit=crop&q=80"]
        }
    ],
    "jewelry": [
        {
            "sku": "JEWEL-TMP-001",
            "name": "Antique Gold Temple Jewellery Matte Finish Necklace Set",
            "category_name": "Fashion Jewelry",
            "gender": "women",
            "price": 1899.00,
            "color": "Gold",
            "fabric": "Brass / Alloy",
            "description": "South Indian style matte finish temple necklace set with Lakshmi design and matching jhumkas.",
            "sizes": ["Standard"],
            "stock_count": 20,
            "image_urls": ["https://images.unsplash.com/photo-1599643478518-a784e5dc4c8f?w=600&auto=format&fit=crop&q=80"]
        },
        {
            "sku": "JEWEL-KND-002",
            "name": "Kundan & Pearl Traditional Choker Set with Earrings",
            "category_name": "Fashion Jewelry",
            "gender": "women",
            "price": 2499.00,
            "color": "Cream / Gold",
            "fabric": "Kundan / Pearls",
            "description": "Handcrafted bridal Kundan choker necklace with cluster pearl hangings and adjustable dori.",
            "sizes": ["Standard"],
            "stock_count": 15,
            "image_urls": ["https://images.unsplash.com/photo-1535632066927-ab7c9ab60908?w=600&auto=format&fit=crop&q=80"]
        }
    ]
}

@router.post("/seed-starter-pack", status_code=status.HTTP_201_CREATED)
def seed_starter_pack(
    background_tasks: BackgroundTasks,
    pack_type: str = Query("silk_sarees", description="Starter pack type: 'silk_sarees', 'ethnic_wear', or 'jewelry'"),
    db: Session = Depends(get_db),
    org: models.Organization = Depends(security.get_current_org),
    current_user: models.User = Depends(security.require_role("owner"))
):
    """
    Seeds a pre-configured starter product pack into the merchant's catalog,
    instantly equipping the AI with real inventory for onboarding tests.
    """
    if pack_type not in STARTER_PACKS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid pack_type '{pack_type}'. Available options: {list(STARTER_PACKS.keys())}"
        )

    pack_items = STARTER_PACKS[pack_type]
    seeded_products = []

    for item in pack_items:
        # Category resolution
        cat_id = None
        if item.get("category_name"):
            category = db.query(models.Category).filter(
                models.Category.organization_id == org.id,
                models.Category.name.ilike(item["category_name"])
            ).first()
            if not category:
                category = models.Category(organization_id=org.id, name=item["category_name"])
                db.add(category)
                db.commit()
                db.refresh(category)
            cat_id = category.id

        # Unique SKU generation per organization
        sku = f"{org.id.hex[:4].upper()}-{item['sku']}"
        existing = db.query(models.Product).filter(
            models.Product.organization_id == org.id,
            models.Product.sku == sku
        ).first()

        if existing:
            # Update existing
            existing.name = item["name"]
            existing.price = Decimal(str(item["price"]))
            existing.color = item["color"]
            existing.fabric = item["fabric"]
            existing.description = item["description"]
            existing.sizes = item["sizes"]
            existing.stock_count = item["stock_count"]
            existing.image_urls = item["image_urls"]
            existing.category_id = cat_id
            existing.embedding_status = "pending"
            db.commit()
            db.refresh(existing)
            seeded_products.append(existing)
            background_tasks.add_task(generate_product_embedding_task, SessionLocal, str(existing.id))
        else:
            # Create new
            prod = models.Product(
                organization_id=org.id,
                category_id=cat_id,
                sku=sku,
                name=item["name"],
                gender=item.get("gender", "women"),
                price=Decimal(str(item["price"])),
                color=item["color"],
                fabric=item["fabric"],
                description=item["description"],
                sizes=item["sizes"],
                stock_count=item["stock_count"],
                image_urls=item["image_urls"],
                embedding_status="pending"
            )
            db.add(prod)
            db.commit()
            db.refresh(prod)
            seeded_products.append(prod)
            background_tasks.add_task(generate_product_embedding_task, SessionLocal, str(prod.id))

    return {
        "status": "success",
        "pack_type": pack_type,
        "seeded_count": len(seeded_products),
        "products": [
            {
                "id": str(p.id),
                "sku": p.sku,
                "name": p.name,
                "price": float(p.price),
                "stock_count": p.stock_count,
                "category": item.get("category_name")
            }
            for p, item in zip(seeded_products, pack_items)
        ]
    }
