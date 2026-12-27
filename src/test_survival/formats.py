"""Canonical fixed result headers."""
COMMITS=['index','sha','date','subject','changes-src-main','changes-pom']
DEV=['class','method','kind']
LLM=['file','class','method','kind','body_hash','round','technique']
STATE_CHANGES=['index','sha','group','id','change','state','flaky']
TEST_OUTCOMES=['group','id','outcome','broken_commits','first_broken_index','last_state']
TESTS_AT_T=['group','id','state']
LINES=['file','line','covered','covered_passing']


def survival(groups):return ['index','sha','date','subject','evaluated']+[g+s for g in groups for s in ['_alive','_broken','_recovered','_never_failed']]


def changed(groups):
    fields=['index','sha','date','subject']
    for partition in ['all','scope','other']:
        fields.append(partition+'_executable')
        fields.extend(partition+'_'+g+s for g in groups for s in ['_covered','_percent','_covered_passing'])
    fields.extend(g+s for g in groups for s in ['_broken','_pre_image_covered'])
    return fields
