-- ── Tables ──────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS impianto (
    id_impianto    INTEGER       PRIMARY KEY,
    gestore        VARCHAR(255)  NOT NULL,
    bandiera       VARCHAR(100)  NOT NULL,
    tipo_impianto  VARCHAR(20)   NOT NULL,
    nome_impianto  VARCHAR(255),
    indirizzo      VARCHAR(255),
    comune         VARCHAR(100)  NOT NULL,
    provincia      CHAR(2)       NOT NULL,
    latitudine     DECIMAL(17,14),
    longitudine    DECIMAL(17,14),
    CONSTRAINT chk_coordinate_pair CHECK (
        (latitudine IS NULL) = (longitudine IS NULL)
    ),
    CONSTRAINT chk_location_required CHECK (
        indirizzo IS NOT NULL OR latitudine IS NOT NULL
    )
);

CREATE TABLE IF NOT EXISTS prezzo (
    id_impianto     INTEGER      NOT NULL,
    desc_carburante VARCHAR(60)  NOT NULL,
    is_self         BOOLEAN      NOT NULL,
    prezzo          DECIMAL(6,3) NOT NULL,
    dt_comu         TIMESTAMP    NOT NULL,
    PRIMARY KEY (id_impianto, desc_carburante, is_self),
    FOREIGN KEY (id_impianto) REFERENCES impianto(id_impianto)
);

-- ── Indexes ─────────────────────────────────────────────────────────

CREATE INDEX IF NOT EXISTS idx_prezzo_carburante
    ON prezzo (desc_carburante);

CREATE INDEX IF NOT EXISTS idx_prezzo_dt_comu
    ON prezzo (dt_comu);

CREATE INDEX IF NOT EXISTS idx_impianto_provincia
    ON impianto (provincia COLLATE NOCASE);

CREATE INDEX IF NOT EXISTS idx_impianto_comune
    ON impianto (comune COLLATE NOCASE);
