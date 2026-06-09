import datetime
import logging
from typing import Generator, List, Optional
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, Column, Integer, String, Float, DateTime
from sqlalchemy.orm import declarative_base, sessionmaker, Session

# ==========================================
# 1. LOGGING & CONFIGURATION CONTEXT
# ==========================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("DevvinciiGrid")

import os

# Check if running on Vercel, if so, force SQLite into /tmp
if os.environ.get("VERCEL"):
    DATABASE_URL = "sqlite:////tmp/grid.db"
else:
    DATABASE_URL = "sqlite:///./grid.db"
HEARTBEAT_THRESHOLD_SECONDS = 30

# ==========================================
# 2. DATABASE SETUP & ORM MODELS
# ==========================================
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class NodeModel(Base):
    """
    SQLAlchemy Model representing a remote agent/node within the grid.
    """

    __tablename__ = "nodes"

    id = Column(Integer, primary_key=True, index=True)
    node_id = Column(String, unique=True, index=True, nullable=False)
    hostname = Column(String, nullable=False)
    os = Column(String, nullable=False)
    cpu_count = Column(Integer, nullable=False)
    ram_gb = Column(Float, nullable=False)
    cpu_usage = Column(Float, default=0.0)
    ram_usage = Column(Float, default=0.0)
    status = Column(String, default="OFFLINE")
    last_seen = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


# Automatically create the database and tables if they do not exist
logger.info("Initializing database and generating tables if missing...")
Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    """
    Dependency provider for database sessions ensuring proper lifecycle cleanup.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ==========================================
# 3. UTILITY FUNCTIONS
# ==========================================
def get_utc_now() -> datetime.datetime:
    """
    Returns the current UTC time as a naive datetime object to maintain
    SQLite storage compatibility.
    """
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def compute_status(last_seen: datetime.datetime) -> str:
    """
    Dynamically computes whether a node is ONLINE or OFFLINE based on its
    last received heartbeat.
    """
    now = get_utc_now()
    delta = (now - last_seen).total_seconds()
    return "ONLINE" if delta <= HEARTBEAT_THRESHOLD_SECONDS else "OFFLINE"


# ==========================================
# 4. PYDANTIC SCHEMAS (REQUEST/RESPONSE)
# ==========================================
class RegisterRequest(BaseModel):
    node_id: str = Field(..., description="Unique identification string for the node")
    hostname: str = Field(..., description="Machine hostname")
    os: str = Field(..., description="Operating System type")
    cpu_count: int = Field(..., description="Total available CPU cores", gt=0)
    ram_gb: float = Field(..., description="Total physical RAM in Gigabytes", gt=0)


class HeartbeatRequest(BaseModel):
    node_id: str = Field(..., description="Unique identification string for the node")
    cpu_usage: float = Field(..., description="Current CPU utilization percentage", ge=0.0, le=100.0)
    ram_usage: float = Field(..., description="Current RAM utilization percentage", ge=0.0, le=100.0)


class ActionSuccessResponse(BaseModel):
    success: bool


class NodeResponse(BaseModel):
    node_id: str
    hostname: str
    os: str
    cpu_count: int
    ram_gb: float
    cpu_usage: float
    ram_usage: float
    status: str
    last_seen: datetime.datetime

    class Config:
        from_attributes = True


class ClusterStatsResponse(BaseModel):
    total_nodes: int
    online_nodes: int
    offline_nodes: int
    total_ram_gb: float
    avg_cpu_usage: float


# ==========================================
# 5. FASTAPI APPLICATION SETUP
# ==========================================
app = FastAPI(
    title="Devvincii Grid Coordinator",
    description="Production-ready MVP coordinator tracking remote agent lifecycles and machine metrics.",
    version="0.1",
)

# Enable Cross-Origin Resource Sharing (CORS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup():
    logger.info("==================================================")
    logger.info("  Devvincii Grid Service successfully started up! ")
    logger.info("  Swagger UI available at: http://127.0.0.1:8000/docs ")
    logger.info("==================================================")


# ==========================================
# 6. API ENDPOINTS
# ==========================================
@app.get("/", tags=["System"])
def root_endpoint():
    """
    Basic service identification metadata.
    """
    return {"service": "Devvincii Grid", "version": "0.1"}


@app.post("/register", response_model=ActionSuccessResponse, status_code=status.HTTP_200_OK, tags=["Nodes"])
def register_node(payload: RegisterRequest, db: Session = Depends(get_db)):
    """
    Registers a new node or updates hardware configuration specs of an existing one.
    """
    now = get_utc_now()
    existing_node = db.query(NodeModel).filter(NodeModel.node_id == payload.node_id).first()

    if existing_node:
        logger.info(f"Updating hardware properties for existing node: {payload.node_id}")
        existing_node.hostname = payload.hostname
        existing_node.os = payload.os
        existing_node.cpu_count = payload.cpu_count
        existing_node.ram_gb = payload.ram_gb
        existing_node.last_seen = now
        existing_node.updated_at = now
    else:
        logger.info(f"Registering a brand new cluster node entry: {payload.node_id}")
        new_node = NodeModel(
            node_id=payload.node_id,
            hostname=payload.hostname,
            os=payload.os,
            cpu_count=payload.cpu_count,
            ram_gb=payload.ram_gb,
            cpu_usage=0.0,
            ram_usage=0.0,
            status="ONLINE",
            last_seen=now,
            created_at=now,
            updated_at=now,
        )
        db.add(new_node)

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to commit database modifications during registration: {str(e)}")
        raise HTTPException(status_code=500, detail="Internal server persistence error")

    return {"success": True}


@app.post("/heartbeat", response_model=ActionSuccessResponse, status_code=status.HTTP_200_OK, tags=["Nodes"])
def process_heartbeat(payload: HeartbeatRequest, db: Session = Depends(get_db)):
    """
    Receives current runtime performance metrics from active grid nodes to update their statuses.
    """
    now = get_utc_now()
    node = db.query(NodeModel).filter(NodeModel.node_id == payload.node_id).first()

    if not node:
        logger.warning(f"Rejected heartbeat from unregistered node ID: {payload.node_id}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Node with identifier '{payload.node_id}' is not registered.",
        )

    node.cpu_usage = payload.cpu_usage
    node.ram_usage = payload.ram_usage
    node.last_seen = now
    node.updated_at = now

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Database error writing heartbeat updates: {str(e)}")
        raise HTTPException(status_code=500, detail="Internal server database anomaly")

    return {"success": True}


@app.get("/nodes", response_model=List[NodeResponse], tags=["Nodes"])
def get_all_nodes(db: Session = Depends(get_db)):
    """
    Retrieves all cluster nodes with real-time computed dynamic online statuses.
    """
    nodes = db.query(NodeModel).all()
    response_list = []

    for node in nodes:
        current_status = compute_status(node.last_seen)
        response_list.append(
            NodeResponse(
                node_id=node.node_id,
                hostname=node.hostname,
                os=node.os,
                cpu_count=node.cpu_count,
                ram_gb=node.ram_gb,
                cpu_usage=node.cpu_usage,
                ram_usage=node.ram_usage,
                status=current_status,
                last_seen=node.last_seen,
            )
        )

    return response_list


@app.get("/nodes/{node_id}", response_model=NodeResponse, tags=["Nodes"])
def get_single_node(node_id: str, db: Session = Depends(get_db)):
    """
    Fetches comprehensive specific details of an isolated operational cluster node.
    """
    node = db.query(NodeModel).filter(NodeModel.node_id == node_id).first()
    if not node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Node allocation mapping '{node_id}' does not exist.",
        )

    return NodeResponse(
        node_id=node.node_id,
        hostname=node.hostname,
        os=node.os,
        cpu_count=node.cpu_count,
        ram_gb=node.ram_gb,
        cpu_usage=node.cpu_usage,
        ram_usage=node.ram_usage,
        status=compute_status(node.last_seen),
        last_seen=node.last_seen,
    )


@app.get("/stats", response_model=ClusterStatsResponse, tags=["Metrics"])
def get_cluster_stats(db: Session = Depends(get_db)):
    """
    Aggregates metrics and computes absolute deployment statistics for the entire engine framework.
    """
    nodes = db.query(NodeModel).all()

    total_nodes = len(nodes)
    online_nodes = 0
    offline_nodes = 0
    total_ram_gb = 0.0
    combined_cpu_usage = 0.0

    for node in nodes:
        current_status = compute_status(node.last_seen)
        if current_status == "ONLINE":
            online_nodes += 1
        else:
            offline_nodes += 1

        total_ram_gb += node.ram_gb
        combined_cpu_usage += node.cpu_usage

    avg_cpu_usage = round(combined_cpu_usage / total_nodes, 1) if total_nodes > 0 else 0.0

    return ClusterStatsResponse(
        total_nodes=total_nodes,
        online_nodes=online_nodes,
        offline_nodes=offline_nodes,
        total_ram_gb=round(total_ram_gb, 2),
        avg_cpu_usage=avg_cpu_usage,
    )