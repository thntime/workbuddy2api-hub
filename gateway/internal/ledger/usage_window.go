package ledger

import (
	"database/sql"
	"math"
)

// AccountModelTokens sums successful, recorded usage for one account and model
// at or after since. Missing-usage, failed and client-aborted rows contribute
// zero, matching the remaining-usage fold used by the Python kernel.
func (s *Store) AccountModelTokens(account, model string, since float64) (int64, error) {
	if !validID(account) || !validID(model) || math.IsNaN(since) || math.IsInf(since, 0) || since < 0 {
		return 0, ErrInvalid
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	var total int64
	err := s.transaction(readTx, func(tx *sql.Tx) error {
		return tx.QueryRow(`SELECT coalesce(sum(total_tokens),0) FROM events
			WHERE account=? AND model=? AND at>=? AND id>0 AND n=1 AND outcome='completed'
			  AND CASE WHEN json_valid(CAST(raw AS TEXT)) THEN
			    coalesce(json_extract(CAST(raw AS TEXT),'$.error'),0)=0
			    AND coalesce(json_extract(CAST(raw AS TEXT),'$.usage_missing'),0)=0
			    AND json_extract(CAST(raw AS TEXT),'$._agg') IS NULL
			  ELSE 0 END`, account, model, since).Scan(&total)
	})
	return total, err
}
