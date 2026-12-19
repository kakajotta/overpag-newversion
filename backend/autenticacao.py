import hashlib

from fastapi import HTTPException, Request


def bearer(authorization: str | None):
    partes = (authorization or "").split()
    if len(partes) != 2 or partes[0].lower() != "bearer" or len(partes[1]) > 512:
        raise HTTPException(401, "Credencial ausente ou inválida", headers={"WWW-Authenticate": "Bearer"})
    return partes[1]


def hash_terminal(request: Request):
    return hashlib.sha256(bearer(request.headers.get("authorization")).encode()).hexdigest()


async def autenticar_maquina(request: Request, id_maquina: str):
    maquinas = await request.app.state.banco.linhas(
        "overpag_maquinas", "id_maquina", id_maquina=id_maquina,
        token_sha256=hash_terminal(request), habilitada="true",
    )
    if not maquinas:
        raise HTTPException(403, "Credencial inválida para esta máquina")
