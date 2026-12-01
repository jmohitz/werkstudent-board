"""Job sources. One module per kind:

  jobspy_sites  Indeed, LinkedIn, Google... through the JobSpy library   (per search term)
  linkedin      LinkedIn's rate-limit guard, job pages after the scan
  boards        Arbeitsagentur, StepStone, Jooble, XING, Fraunhofer, Jobware   (per search term)
  feeds         Arbeitnow, Adzuna, GermanTechJobs, Max Planck, ...   (once per run)
  careers       company career pages through their ATS feeds   (once per run)
  common        shared helpers and the row format every source returns

Every source returns a DataFrame with the columns of common.job().
"""
