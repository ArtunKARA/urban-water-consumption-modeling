-- Enable the explicit institutional pilot environment alongside synthetic and public_research.
ALTER TABLE study DROP CONSTRAINT IF EXISTS study_environment_check;
ALTER TABLE study ADD CONSTRAINT study_environment_check
    CHECK (environment IN ('synthetic', 'public_research', 'institutional'));
