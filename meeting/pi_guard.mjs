// Loaded explicitly in an ephemeral Pi session. Never pass model-chosen arguments on.
export default function meetingGuard(pi) {
  let used=false
  const expected=process.env.MEETING_TOOL
  const query=process.env.MEETING_QUERY
  pi.on('tool_call', async event=>{
    if(used||!query||event.toolName!==expected||!event.input){
      return {block:true,reason:'本轮仅能进行一次指定的只读检索。'}
    }
    used=true
    for(const field of Object.keys(event.input)) delete event.input[field]
    event.input.query=query
    if(expected.endsWith('__knowledge_search'))event.input.limit=3
    else if(expected.endsWith('__opensearch_search')){
      event.input.max_results=3
      event.input.save_to_kb=false
    }else if(expected.endsWith('__web_search')){
      event.input.numResults=3
      event.input.provider='exa'
    }else return {block:true,reason:'未授权的工具。'}
  })
}
