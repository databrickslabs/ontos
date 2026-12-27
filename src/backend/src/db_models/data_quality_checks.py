"""
Database models for data quality checks.

Stores results of data quality check runs on data contracts.
"""

from datetime import datetime
from sqlalchemy import Column, String, DateTime, Text, Boolean, ForeignKey, Index, Integer, Float, text
from sqlalchemy.orm import relationship

from src.common.database import Base


class DataQualityCheckRunDb(Base):
    """Store data quality check runs per contract"""
    __tablename__ = 'data_quality_check_runs'

    id = Column(String, primary_key=True)
    contract_id = Column(String, ForeignKey('data_contracts.id'), nullable=False, index=True)
    status = Column(String, default='running', nullable=False, index=True)  # running|succeeded|failed
    started_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    checks_passed = Column(Integer, default=0, nullable=False)
    checks_failed = Column(Integer, default=0, nullable=False)
    score = Column(Float, default=0.0, nullable=False)
    error_message = Column(Text, nullable=True)
    # What ran the checks (#2236): 'dqx' for the authored rules; None for the
    # built-in property checks
    source = Column(String(32), nullable=True)
    # The source's run: for 'dqx' the Databricks job run id
    external_run_id = Column(String(255), nullable=True)
    # Why the app ended the run (job failed, cancelled, lost ...); None when the job did
    error_code = Column(String(64), nullable=True)
    triggered_by = Column(String, nullable=True)

    __table_args__ = (
        # a job run gives a contract one run, even when it runs again (#2236)
        Index('ux_dq_check_runs_external', 'contract_id', 'source', 'external_run_id', unique=True,
              postgresql_where=text('external_run_id IS NOT NULL'),
              sqlite_where=text('external_run_id IS NOT NULL')),
    )

    # Relationship to results
    results = relationship("DataQualityCheckResultDb", back_populates="run", cascade="all, delete-orphan", lazy="selectin")

    def __repr__(self):
        return f"<DataQualityCheckRunDb(id='{self.id}', contract_id='{self.contract_id}', status='{self.status}', score={self.score})>"


class DataQualityCheckResultDb(Base):
    """Store individual data quality check results"""
    __tablename__ = 'data_quality_check_results'

    id = Column(String, primary_key=True)
    run_id = Column(String, ForeignKey('data_quality_check_runs.id'), nullable=False, index=True)
    contract_id = Column(String, nullable=False, index=True)
    object_name = Column(String, nullable=False)  # Table name
    check_type = Column(String, nullable=False)  # required|unique|range|length|pattern
    column_name = Column(String, nullable=True)
    passed = Column(Boolean, default=False, nullable=False)
    violations_count = Column(Integer, default=0, nullable=False)
    message = Column(Text, nullable=True)
    # The rule (data_contract_quality_checks.id) of the result (#2236); None for the
    # built-in checks. No foreign key: results are history.
    check_id = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)

    # Relationship to run
    run = relationship("DataQualityCheckRunDb", back_populates="results")

    def __repr__(self):
        return f"<DataQualityCheckResultDb(id='{self.id}', check_type='{self.check_type}', passed={self.passed})>"
