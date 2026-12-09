import os
import re
import httpx
from fastapi import FastAPI, HTTPException, Request, Response, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.responses import JSONResponse

app = FastAPI(title="API Gateway - Dulce Hogar")


# Si un servicio interno no responde, el usuario recibe un 502 controlado (no un 500 genérico)
@app.exception_handler(httpx.RequestError)
async def servicio_no_disponible(request: Request, exc: httpx.RequestError):
    return JSONResponse(
        status_code=502,
        content={"detail": "Servicio interno no disponible. Intenta nuevamente en unos instantes."}
    )

# Permitir que tu Frontend (Live Server) se conecte sin problemas de CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], # En producción se pone la URL exacta
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

security = HTTPBearer(auto_error=False)

# URLs de los microservicios
AUTH_URL = "http://127.0.0.1:8100"
INVENTORY_URL = "http://127.0.0.1:9200"
ORDERS_URL = "http://127.0.0.1:9400"
PAYMENTS_URL = "http://127.0.0.1:9500"
CLIENTS_URL = "http://127.0.0.1:9300"

# Correo reservado para la cuenta operador (no se puede registrar desde la ruta pública)
ADMIN_EMAIL = "admin@dulcehogar.cl"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Secretos cargados desde variables de entorno 
INTERNAL_GATEWAY_SECRET = os.getenv("INTERNAL_GATEWAY_SECRET")
INTROSPECTION_SECRET = os.getenv("OUT_INTROSPECTION_SECRET")

if not INTERNAL_GATEWAY_SECRET or not INTROSPECTION_SECRET:
    raise RuntimeError("Faltan variables de entorno: INTERNAL_GATEWAY_SECRET o OUT_INTROSPECTION_SECRET")

# Función que valida el token del usuario consultando al AuthService
async def authenticate_client(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not credentials:
        raise HTTPException(status_code=401, detail="Token requerido")
    
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            response = await client.post(
                f"{AUTH_URL}/introspect",
                json={"token": credentials.credentials},
                headers={"X-Gateway-Secret": INTROSPECTION_SECRET}
            )
            data = response.json()
            if not data.get("active"):
                raise HTTPException(status_code=401, detail="Token inválido o expirado")
            return data # Retorna los datos del usuario (username, roles, etc)
        except httpx.RequestError:
            raise HTTPException(status_code=502, detail="Error de conexión con AuthService")

# ==========================================
# RUTAS PÚBLICAS (No requieren token)
# ==========================================

# ==========================================
# REGISTRO UNIFICADO (Auth + perfil en Clients) y CONTACTO
# ==========================================

async def _json_o_400(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Cuerpo JSON inválido")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Cuerpo JSON inválido")
    return body

@app.post("/api/register", status_code=201)
async def register(request: Request):
    """Alta de cuenta cliente en una sola operación: crea la cuenta en Auth y su perfil en Clients."""
    body = await _json_o_400(request)
    nombre = str(body.get("nombre", "")).strip()
    email = str(body.get("email", "")).strip()
    password = str(body.get("password", ""))

    if not 2 <= len(nombre) <= 100:
        raise HTTPException(status_code=400, detail="El nombre debe tener entre 2 y 100 caracteres")
    if len(email) > 120 or not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Correo electrónico inválido")
    if not 6 <= len(password) <= 128:
        raise HTTPException(status_code=400, detail="La contraseña debe tener entre 6 y 128 caracteres")
    if email.lower() == ADMIN_EMAIL:
        raise HTTPException(status_code=403, detail="Ese correo está reservado")

    async with httpx.AsyncClient(timeout=10.0) as client:
        # 1) Cuenta en Auth (si el usuario ya existe, Auth responde 400 y se devuelve tal cual)
        r_auth = await client.post(f"{AUTH_URL}/register", json={"username": email, "password": password})
        if r_auth.status_code not in (200, 201):
            return Response(content=r_auth.content, status_code=r_auth.status_code, media_type="application/json")
        # 2) Perfil en Clients (400 = el perfil ya existía: se acepta)
        r_cli = await client.post(
            f"{CLIENTS_URL}/clients",
            json={"nombre": nombre, "email": email},
            headers={"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET}
        )
        if r_cli.status_code not in (201, 400):
            raise HTTPException(
                status_code=502,
                detail="La cuenta se creó, pero no se pudo crear el perfil. Intenta más tarde."
            )
    return {"email": email, "nombre": nombre, "mensaje": "Cuenta creada. Ya puedes iniciar sesión."}

@app.post("/api/contact", status_code=201)
async def send_contact(request: Request):
    """Formulario de contacto: el mensaje se guarda en el servicio Clients."""
    body = await _json_o_400(request)
    async with httpx.AsyncClient(timeout=10.0) as client:
        res = await client.post(
            f"{CLIENTS_URL}/contact",
            json=body,
            headers={"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET}
        )
        return Response(content=res.content, status_code=res.status_code, media_type="application/json")

@app.get("/api/contact")
async def list_contact(auth: dict = Depends(authenticate_client)):
    """Los mensajes recibidos solo los ve el operador."""
    if "operador" not in auth.get("roles", []):
        raise HTTPException(status_code=403, detail="Se requieren permisos de operador")
    async with httpx.AsyncClient(timeout=10.0) as client:
        res = await client.get(
            f"{CLIENTS_URL}/contact",
            headers={"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET}
        )
        return Response(content=res.content, status_code=res.status_code, media_type="application/json")

@app.post("/api/login")
async def login(request: Request):
    body = await request.json()
    async with httpx.AsyncClient(timeout = 10.0) as client:
        res = await client.post(f"{AUTH_URL}/login", json=body)
        return Response(content=res.content, status_code=res.status_code)

@app.post("/api/logout")
async def logout(request: Request):
    body = await request.json()
    async with httpx.AsyncClient(timeout=10.0) as client:
        res = await client.post(f"{AUTH_URL}/logout", json=body)
        return Response(content=res.content, status_code=res.status_code)

@app.get("/api/products")
async def get_products():
    # Inyecta el secreto para que el microservicio de inventario responda
    async with httpx.AsyncClient() as client:
        res = await client.get(f"{INVENTORY_URL}/products", headers={"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET})
        return Response(content=res.content, status_code=res.status_code, media_type="application/json")

@app.post("/api/products")
async def create_product(request: Request, auth: dict = Depends(authenticate_client)):
    # Validación de rol en el Gateway: Solo "operador" puede pasar
    roles = auth.get("roles", [])
    if "operador" not in roles:
        raise HTTPException(status_code=403, detail="Se requieren permisos de operador")
    
    body = await request.json()
    async with httpx.AsyncClient() as client:
        res = await client.post(
            f"{INVENTORY_URL}/products", 
            json=body, 
            headers={"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET}
        )
        return Response(content=res.content, status_code=res.status_code)
    
# ==========================================
# RUTAS PROTEGIDAS (Requieren Token Bearer)
# ==========================================

@app.get("/api/clients/{email}")
async def get_client(email: str, auth: dict = Depends(authenticate_client)):
    headers = {
        "X-Gateway-Secret": INTERNAL_GATEWAY_SECRET,
        "X-Authenticated-User": auth["username"] # Inyectamos quién pregunta
    }
    async with httpx.AsyncClient() as client:
        res = await client.get(f"{CLIENTS_URL}/clients/{email}", headers=headers)
        return Response(content=res.content, status_code=res.status_code)

@app.post("/api/orders")
async def create_order(request: Request, auth: dict = Depends(authenticate_client)):
    body = await request.json()
    if body.get("cliente_email") != auth["username"]:
        raise HTTPException(status_code=403, detail="No puedes crear pedidos a nombre de otro usuario")
    headers = {
        "X-Gateway-Secret": INTERNAL_GATEWAY_SECRET,
        "X-Authenticated-User": auth["username"]
    }
    async with httpx.AsyncClient() as client:
        res = await client.post(f"{ORDERS_URL}/orders", json=body, headers=headers)
        return Response(content=res.content, status_code=res.status_code)

@app.post("/api/payments")
async def process_payment(request: Request, auth: dict = Depends(authenticate_client)):
    body = await request.json()
    headers = {
        "X-Gateway-Secret": INTERNAL_GATEWAY_SECRET,
        "X-Authenticated-User": auth["username"]
    }
    async with httpx.AsyncClient() as client:
        res = await client.post(f"{PAYMENTS_URL}/payments", json=body, headers=headers)
        return Response(content=res.content, status_code=res.status_code)

@app.post("/graphql")
async def graphql_proxy(request: Request, auth: dict = Depends(authenticate_client)):
    body = await request.body()
    roles = ",".join(auth.get("roles", []))
    headers = {
        "Content-Type": "application/json",
        "X-Gateway-Secret": INTERNAL_GATEWAY_SECRET,
        "X-Authenticated-User": auth["username"],
        "X-Authenticated-Roles": roles
    }
    async with httpx.AsyncClient() as client_http:
        try:
            res = await client_http.post(
                "http://127.0.0.1:8090/graphql",
                content=body,
                headers=headers
            )
            return Response(
                content=res.content,
                status_code=res.status_code,
                media_type=res.headers.get("content-type", "application/json")
            )
        except httpx.RequestError:
            raise HTTPException(status_code=502, detail="Error al conectar con GraphQL Gateway")
        
@app.post("/api/clients")
async def register_client(request: Request):
    body = await request.json()
    async with httpx.AsyncClient() as client:
        res = await client.post(
            f"{CLIENTS_URL}/clients",
            json=body,
            headers={"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET}
        )
        return Response(content=res.content, status_code=res.status_code)

@app.put("/api/products/{product_id}")
async def update_product(product_id: str, request: Request, auth: dict = Depends(authenticate_client)):
    roles = auth.get("roles", [])
    if "operador" not in roles:
        raise HTTPException(status_code=403, detail="Se requieren permisos de operador")
    
    body = await request.json()
    async with httpx.AsyncClient() as client:
        res = await client.put(
            f"{INVENTORY_URL}/products/{product_id}",
            json=body,
            headers={"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET}
        )
        return Response(content=res.content, status_code=res.status_code)


@app.delete("/api/products/{product_id}")
async def delete_product(product_id: str, auth: dict = Depends(authenticate_client)):
    roles = auth.get("roles", [])
    if "operador" not in roles:
        raise HTTPException(status_code=403, detail="Se requieren permisos de operador")
    
    async with httpx.AsyncClient() as client:
        res = await client.delete(
            f"{INVENTORY_URL}/products/{product_id}",
            headers={"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET}
        )
        return Response(content=res.content, status_code=res.status_code)


@app.get("/api/orders/{email}")
async def get_orders(email: str, auth: dict = Depends(authenticate_client)):
    # Verificamos propiedad: si no es el dueño, debe ser operador
    roles = auth.get("roles", [])
    if auth["username"] != email and "operador" not in roles:
        raise HTTPException(status_code=403, detail="No tienes permiso para ver estos pedidos")
    
    headers = {
        "X-Gateway-Secret": INTERNAL_GATEWAY_SECRET,
        "X-Authenticated-User": auth["username"]
    }
    async with httpx.AsyncClient() as client:
        res = await client.get(f"{ORDERS_URL}/orders/{email}", headers=headers)
        return Response(content=res.content, status_code=res.status_code)